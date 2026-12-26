# Tesla Powerwall

For the inverters Predbat supports and the steps every set-up shares, see [Inverter setup](inverter-setup.md).

## Teslemetry component (beta)

!!! warning "Beta"
    Predbat's built-in Teslemetry component is in **beta** and under active development. It is not yet recommended for general use - expect issues and please report them on GitHub. For a proven setup today, use the [manual configuration](#manual-configuration-via-home-assistant-integrations) below.

The component needs only your token in `apps.yaml` and no Home Assistant Tesla integration (`site_id` is optional - omit it to use the first site on your account):

```yaml
  teslemetry_key: !secret teslemetry_key
  teslemetry_site_id: 'your-energy-site-id'  # optional: omit to use the first site on your account
  teslemetry_automatic: True
  #teslemetry_tbc_control: False  # optional: on by default, uncomment to opt out - see below
```

Keep the token in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Copy the template [teslemetry.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry.yaml) over the top of your `apps.yaml` and edit for your system. See [Tesla Powerwall Teslemetry API](components-inverters.md#tesla-powerwall-teslemetry-api-teslemetry) for details.

`teslemetry_tbc_control` is on by default - that is the default *within* this beta component, which as a whole is still covered by the beta warning above; it is not a statement that the control path has graduated. Predbat pushes a control-signal tariff (0p over the charge window, 100p over the export window once it has started, 50p import elsewhere) and switches the Powerwall to Time-Based Control, so Tesla's own Opticaster runs the charge at full rate rather than the slower reserve-driven charge. The 100p band reaches at most 30 minutes ahead and is extended 20 minutes at a time while the export window runs, because over a long flat band Tesla can cover the house first and leave the export until the end, losing part of it. Each extension is a tariff push, so a long export window uses more Teslemetry commands: about 10 for a 3-hour window. When neither window is in the tariff it is a flat 50p, which gives Time-Based Control no reason to cover house load from the battery, so in that state Predbat uses Self-Powered mode instead and switches back to Time-Based Control as soon as a window is committed. Expect the Tesla app to move between the two modes during the day. While it is on, Predbat's charge and export target percentages are advisory, because Tesla decides how much energy actually moves. Grid charging under this mode is on inside a charge window that is below target, and off everywhere else (including the demand and export states) apart from the short top-up described next. Powerwall firmware since 25.18.4 honours a backup reserve of 0-80% or exactly 100%, nothing in between, and it fills a 100% reserve from the grid whatever the grid-charging setting says. So when Predbat wants to hold the battery somewhere from 81% to 96% - a freeze charge, a hold at a charge target, or a `set_reserve_min` set that high - it sets the reserve to 80% with grid charging off, so the battery covers the house, and once the battery falls more than 3% below the hold level it tops it back up with a 100% reserve, stopping at the hold level. A hold at 97% or above uses 100%, as the top-up is then at most a few percent. The hold is saved, so a restart within 30 minutes carries on from the same hold level. A change of control state (to charging, exporting or idle) ends the hold. The exception is a hold for the car: so the battery never feeds the car, above 80% it uses a 100% reserve, which tops the battery up from the grid while the car charges. Predbat logs this once, the first time it happens, and the same hold rule applies with `teslemetry_tbc_control` off. To opt out, set `teslemetry_tbc_control: False`: Predbat then pushes your real import/export rates and drives the charge through the backup reserve instead - slower, but the charge and export targets are enforced. For a charge target from 81% to 99%, which the Powerwall does not honour as a reserve, Predbat sets a 100% reserve and stops the charge when the battery reaches the target, so it can go over by a percent or two (a target of 97% or above carries on to full, as a hold there does). While that charge window stays open Predbat charges again as soon as the battery falls below the target, rather than waiting for the 3% drop described above. If Predbat stops running during such a charge, the Powerwall carries on to 100%.

## Teslemetry local control

This setup drives the Powerwall through the [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) Home Assistant integration with the energy site paired to its local Powerwall gateway. Predbat reads everything from Home Assistant entities and controls the battery only with the integration's `teslemetry.dispatch_battery_power` and `teslemetry.resume_battery_operation` actions, so no Teslemetry token goes in `apps.yaml` and the commands go over your local network.

- Install the [Teslemetry integration](https://github.com/Teslemetry/hass-teslemetry) v2026.10.24 or later from the [Marketplace](install.md#hacs-and-the-marketplace) (or HACS on Home Assistant 2026.10 or older), which provides `teslemetry.dispatch_battery_power` and `teslemetry.resume_battery_operation`, and pair your energy site with its local Powerwall gateway
- Copy the template [teslemetry_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry_local.yaml) over the top of your `apps.yaml`, and edit for your system
- Create the two Number helpers and the two pack-total template sensors that the template describes, and set `device_id` to your energy site's device id

Charging dispatches the battery at minus the charge rate Predbat chose, exporting dispatches it at the discharge rate, and charge or export freeze dispatches 0 W to hold it. Predbat writes a new rate after it sends the dispatch, so the first dispatch of a charge or export window can run at the previous rate (after idle, the maximum) for one cycle. Each dispatch lasts 10 minutes and is re-sent every Predbat cycle, so the Powerwall returns to its normal operation on its own if Predbat stops. Predbat never changes the operation mode, export rule, grid charging or backup reserve with this template.

## How Predbat reads a Powerwall's battery level

Tesla's cloud only updates the battery percentage about every 5 minutes, although the battery power updates every time Predbat polls (every 2 minutes). During a fast export that can leave the reading several percent behind the real battery, so an export would run past its target before Predbat saw it arrive.

So Predbat estimates the level in between. When the percentage changes, Predbat takes it as up to date, then works the level down from it using the battery power it measures, every minute, allowing for your battery discharge and inverter losses (`battery_loss_discharge`, `inverter_loss`). The estimate only ever moves down from the last reading: while charging, Predbat uses the reading as it is, so a hold can never ask the Powerwall for a reserve above its real level (which it would fill from the grid). Nor does it go below the backup reserve Predbat last set, as that is where the battery stops. The `sensor.predbat_teslemetry_soc` sensor shows the estimate, with the reading Tesla last reported in its `raw_percent` attribute and that reading's age in `raw_age_seconds`.

## How Predbat holds a Powerwall

This applies to both the Teslemetry component and the manual configuration below (`inverter_type: TESLA`).

A Powerwall has no way to pause its discharge, so when the plan holds the battery (Freeze charging, Hold charging, Hold for car, Hold for iBoost) Predbat sets the backup reserve to the battery's current charge level, **rounded down** to a whole percent. On most other inverters the reserve is set 1% above the charge level, but a Powerwall charges from the grid to reach a backup reserve above its charge level - even with grid charging turned off - so that would turn every hold into a grid import at whatever the current rate is.

The trade-off is that the battery may drift down by just under 1% before the reserve stops it. If the reserve minimum (`set_reserve_min` / `battery_min_soc`) is above the current charge level, the reserve is still set to that minimum and the Powerwall will charge up to it.

With the Teslemetry component, a hold that starts just after a charge would be set too low, as Tesla's reading can be several minutes of charging behind, and the battery would discharge the difference (into the car, in a hold for the car). So for the first reserve of such a hold, up to 80%, the component adds the energy it measured going into the battery since that reading, until Predbat next changes the reserve or 15 minutes pass. That figure is an estimate, so it can be a fraction of a percent high, which the Powerwall tops up from the grid once. `sensor.predbat_teslemetry_soc` and the schedule reserve entity do not include it; the backup reserve entity does.

A Powerwall can't hold flat anywhere from 81% to 96%. It honours a reserve of 0-80% or exactly 100%, so a hold in that band runs as a cycle: the battery covers the house, then the grid tops it back up (see the Teslemetry component above). Each top-up loses energy on the way into and out of the battery. When it plans, Predbat counts that loss against a hold in the band, at the import rate during the hold, so it only plans such a hold when the hold is worth more than the loss. Often it will hold at 80% or below, or charge to 97% or above, instead. The predicted cost shown in the plan does not include this loss.

Predbat also never plans an export window shorter than 10 minutes on a Powerwall. The Powerwall takes a couple of minutes to start exporting, so most of a 5 minute export would be lost.

## Manual configuration via Home Assistant integrations

Integration of the Tesla Powerwall follows the approach outlined in [Ed Hull's blog](https://edhull.co.uk/blog/2025-08-24/predbat-docker-tesla).
Ed's setup only covered Predbat controlling charging the Powerwall, the below configuration (thanks @Slee2112) covers both charging and discharging (exporting).

*Note:* This Predbat Tesla configuration has been developed with a Powerwall 3. It may require changes for older Powerwall models. Please raise a GitHub issue with details of any changes you find are required so the documentation can be updated.

 The Predbat Tesla `apps.yaml` configuration was developed using the Tesla Fleet integration, and you can use this, or you can use the Teslemetry integration which provides easier access to Tesla API's, but requires a [Teslemetry subscription](https://teslemetry.com/)

- Install and configure either the Tesla Fleet integration or Teslemetry integration in Home Assistant
- Copy the template [tesla_powerwall.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/tesla_powerwall.yaml) template over the top of your `apps.yaml`, and edit for your system

Exporting with Powerwall is tricky, as there is no built in button as such to do it, you have to trick the Powerwall to export by changing the tariff options using the Tesla API.

In order to do this you firstly need to create an API refresh token.

- Create 17 input_text helpers to hold the Tesla access and refresh security tokens and your Tesla site id. These can be created via the HA UI, or added to `configuration.yaml`.
  A Home Assistant `input_text` holds at most 255 characters, so each token is split across 8 helpers of 255 characters, enough for a token of up to 2040 characters.
  Tesla's tokens have grown more than once (a current access token can be over 1400 characters); if you set this up with fewer parts, add the missing helpers and update every automation and REST command below, otherwise the token is cut short and the Tesla API calls fail with `401 invalid bearer token`:

```yaml
input_text:
  tesla_refresh_token_part1:
    name: "Tesla Refresh Token - Part 1"
    max: 255
    mode: password

  tesla_refresh_token_part2:
    name: "Tesla Refresh Token - Part 2"
    max: 255
    mode: password

  tesla_refresh_token_part3:
    name: "Tesla Refresh Token - Part 3"
    max: 255
    mode: password

  tesla_refresh_token_part4:
    name: "Tesla Refresh Token - Part 4"
    max: 255
    mode: password

  tesla_refresh_token_part5:
    name: "Tesla Refresh Token - Part 5"
    max: 255
    mode: password

  tesla_refresh_token_part6:
    name: "Tesla Refresh Token - Part 6"
    max: 255
    mode: password

  tesla_refresh_token_part7:
    name: "Tesla Refresh Token - Part 7"
    max: 255
    mode: password

  tesla_refresh_token_part8:
    name: "Tesla Refresh Token - Part 8"
    max: 255
    mode: password

  tesla_access_token_part1:
    name: "Tesla Access Token - Part 1"
    max: 255
    mode: password

  tesla_access_token_part2:
    name: "Tesla Access Token - Part 2"
    max: 255
    mode: password

  tesla_access_token_part3:
    name: "Tesla Access Token - Part 3"
    max: 255
    mode: password

  tesla_access_token_part4:
    name: "Tesla Access Token - Part 4"
    max: 255
    mode: password

  tesla_access_token_part5:
    name: "Tesla Access Token - Part 5"
    max: 255
    mode: password

  tesla_access_token_part6:
    name: "Tesla Access Token - Part 6"
    max: 255
    mode: password

  tesla_access_token_part7:
    name: "Tesla Access Token - Part 7"
    max: 255
    mode: password

  tesla_access_token_part8:
    name: "Tesla Access Token - Part 8"
    max: 255
    mode: password

  tesla_energy_site_id:
    name: "Tesla Energy Site ID"
    unit_of_measurement: ""
    icon: mdi:lightning-bolt-outline
```

You then need to obtain an access token for the API. There are two ways - either use the existing Fleet Integration if you have that setup, or manually obtain them.

## Option 1: Tesla Fleet Integration

The Tesla Fleet integration already handles token exchanges for you. You can simply use this token for the REST API calls.

Create a shell command to access the Tesla Fleet token:

```yaml
shell_command:
  get_tesla_fleet_token: >-
    jq -r 'first(.data.entries[] | select(.domain == "tesla_fleet")) | .data.token.access_token' /config/.storage/core.config_entries
```

Now create an automation to populate the access token:

```yaml
- id: refresh_tesla_access_token
  alias: Refresh Tesla Access Token
  description: Sync Tesla Fleet token from HA integration every hour
  triggers:
    - hours: /1
      trigger: time_pattern
    - event: start
      trigger: homeassistant
  actions:
    - action: shell_command.get_tesla_fleet_token
      response_variable: token_response
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part1
      data:
        value: "{{ token_response.stdout[0:255] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part2
      data:
        value: "{{ token_response.stdout[255:510] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part3
      data:
        value: "{{ token_response.stdout[510:765] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part4
      data:
        value: "{{ token_response.stdout[765:1020] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part5
      data:
        value: "{{ token_response.stdout[1020:1275] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part6
      data:
        value: "{{ token_response.stdout[1275:1530] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part7
      data:
        value: "{{ token_response.stdout[1530:1785] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part8
      data:
        value: "{{ token_response.stdout[1785:] }}"
  mode: single
```

## Option 2: Another integration

- Consult either the [Tesla Fleet API Documentation](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens) or use the [Easy Tesla API Token Generator](https://www.myteslamate.com/tesla-token) to generate an access + refresh token.

- This token needs to be copied, and then split into parts of up to 255 characters each (up to 8 parts), so each part can be copied into the input helpers in order. Set any parts you do not need to an empty value

- An automation then uses the refresh token to generate an access token valid for 8 hours, and a new refresh token than is valid for ~30 days.<BR>
  Create the following automation using the HA UI or by adding to `configuration.yaml`, the automation triggers an automatic refresh of the access token every 8 hours:

```yaml
automation:
  alias: "Refresh Tesla Access Token"
  description: "Refresh Tesla access token every 8 hours"
  trigger:
    platform: time_pattern
    hours: "/8"
  action:
    - service: rest_command.tesla_refresh_token
      response_variable: tesla_response
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part1
      data:
        value: "{{ tesla_response.content.access_token[0:255] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part2
      data:
        value: "{{ tesla_response.content.access_token[255:510] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part3
      data:
        value: "{{ tesla_response.content.access_token[510:765] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part4
      data:
        value: "{{ tesla_response.content.access_token[765:1020] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part5
      data:
        value: "{{ tesla_response.content.access_token[1020:1275] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part6
      data:
        value: "{{ tesla_response.content.access_token[1275:1530] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part7
      data:
        value: "{{ tesla_response.content.access_token[1530:1785] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part8
      data:
        value: "{{ tesla_response.content.access_token[1785:] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part1
      data:
        value: "{{ tesla_response.content.refresh_token[0:255] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part2
      data:
        value: "{{ tesla_response.content.refresh_token[255:510] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part3
      data:
        value: "{{ tesla_response.content.refresh_token[510:765] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part4
      data:
        value: "{{ tesla_response.content.refresh_token[765:1020] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part5
      data:
        value: "{{ tesla_response.content.refresh_token[1020:1275] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part6
      data:
        value: "{{ tesla_response.content.refresh_token[1275:1530] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part7
      data:
        value: "{{ tesla_response.content.refresh_token[1530:1785] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part8
      data:
        value: "{{ tesla_response.content.refresh_token[1785:] }}"
    - service: persistent_notification.create
      data:
        title: "Tesla Tokens Updated"
        message: "Access and refresh tokens have been successfully updated"
      notification_id: "tesla_token_update"
```

## Automations

Whether using Fleet or another method, you will need to create a site ID automation.

Create the following automation using the HA UI or by adding to `configuration.yaml`:

```yaml
automation:
  - alias: "Update Tesla Energy Site ID"
    trigger:
      - platform: homeassistant
        event: start
      - platform: time
        at: "00:00:00"
    action:
      - service: rest_command.tesla_api_get_products
        response_variable: products_response
      - service: input_text.set_value
        target:
          entity_id: input_text.tesla_energy_site_id
        data:
          value: "{{ products_response.content.response[0].energy_site_id }}"
```

- A number of REST commands are required to communicate to the Tesla API's:

    - tesla_refresh_token - automatically regenerates access and refresh tokens,
    - tesla_api_get_products - used to retrieve your Tesla site id,
    - tesla_api_get_current_tariff - retrieves your current Tariff information from the Powerwall,
    - tesla_api_set_export_now_tariff - sets a custom export rate tariff to force the Powerwall to export,
    - tesla_api_set_iog_custom_tariff - returns the Powerwall to the Octopus IOG tariff. Check the rates in the payload match your current tariff rates, or if you are on a different tariff, you will need to customise the REST payload to your tariff details

  In `configuration.yaml` add the following lines:

```yaml
rest_command:
  tesla_refresh_token:
    url: "https://auth.tesla.com/oauth2/v3/token"
    method: POST
    content_type: "application/x-www-form-urlencoded"
    payload: >-
      grant_type=refresh_token&client_id=ownerapi&refresh_token={{
        (states('input_text.tesla_refresh_token_part1') or '') +
        (states('input_text.tesla_refresh_token_part2') or '') +
        (states('input_text.tesla_refresh_token_part3') or '') +
        (states('input_text.tesla_refresh_token_part4') or '') +
        (states('input_text.tesla_refresh_token_part5') or '') +
        (states('input_text.tesla_refresh_token_part6') or '') +
        (states('input_text.tesla_refresh_token_part7') or '') +
        (states('input_text.tesla_refresh_token_part8') or '') }}&scope=openid%20email%20offline_access"

  tesla_api_get_products:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/products"
    method: GET
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') +
          (states('input_text.tesla_access_token_part6') or '') +
          (states('input_text.tesla_access_token_part7') or '') +
          (states('input_text.tesla_access_token_part8') or '') }}

  tesla_api_get_current_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/tariff_rate"
    method: GET
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') +
          (states('input_text.tesla_access_token_part6') or '') +
          (states('input_text.tesla_access_token_part7') or '') +
          (states('input_text.tesla_access_token_part8') or '') }}

  tesla_api_set_export_now_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/time_of_use_settings"
    method: POST
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') +
          (states('input_text.tesla_access_token_part6') or '') +
          (states('input_text.tesla_access_token_part7') or '') +
          (states('input_text.tesla_access_token_part8') or '') }}
      Content-Type: application/json
    payload: >
      {% set now = now() %}
      {% set minute = now.minute %}
      {% set start = now.replace(minute=0) if minute < 30 else now.replace(minute=30) %}
      {% set end = start + timedelta(minutes=60) %}
      {% set ns = namespace(super_off_peak_periods=[]) %}
      {% if start.hour > 0 %}
        {% set ns.super_off_peak_periods = ns.super_off_peak_periods + [{"fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": start.hour, "toMinute": start.minute}] %}
      {% endif %}
      {% if end.hour > 0 %}
        {% set ns.super_off_peak_periods = ns.super_off_peak_periods + [{"fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": end.hour, "fromMinute": end.minute, "toHour": 0, "toMinute": 0}] %}
      {% endif %}
      {
        "tou_settings": {
          "tariff_content_v2": {
            "version": 1,
            "utility": "Octopus Energy",
            "code": "OCTO-IOG-CUSTOM",
            "name": "Octopus IOG (Force Export Now)",
            "currency": "GBP",
            "monthly_minimum_bill": 0,
            "min_applicable_demand": 0,
            "max_applicable_demand": 0,
            "monthly_charges": 0,
            "daily_charges": [
              { "name": "Charge", "amount": 0 }
            ],
            "daily_demand_charges": {},
            "demand_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": { "rates": {} }
            },
            "energy_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": {
                "rates": {
                  "SUPER_OFF_PEAK": 0.07,
                  "ON_PEAK": 0.31
                }
              }
            },
            "seasons": {
              "AllYear": {
                "fromMonth": 1,
                "fromDay": 1,
                "toMonth": 12,
                "toDay": 31,
                "tou_periods": {
                  "SUPER_OFF_PEAK": {
                    "periods": {{ ns.super_off_peak_periods | tojson }}
                  },
                  "ON_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": {{ start.hour }}, "fromMinute": {{ start.minute }}, "toHour": {{ end.hour }}, "toMinute": {{ end.minute }} }
                    ]
                  }
                }
              }
            },
            "sell_tariff": {
              "min_applicable_demand": 0,
              "max_applicable_demand": 0,
              "monthly_minimum_bill": 0,
              "monthly_charges": 0,
              "utility": "Octopus Energy",
              "daily_charges": [
                { "name": "Charge", "amount": 0 }
              ],
              "demand_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": { "rates": {} }
              },
              "energy_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": {
                  "rates": {
                    "SUPER_OFF_PEAK": 0.07,
                    "ON_PEAK": 0.30
                  }
                }
              },
              "seasons": {
                "AllYear": {
                  "fromMonth": 1,
                  "fromDay": 1,
                  "toMonth": 12,
                  "toDay": 31,
                  "tou_periods": {
                    "SUPER_OFF_PEAK": {
                      "periods": {{ ns.super_off_peak_periods | tojson }}
                    },
                    "ON_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": {{ start.hour }}, "fromMinute": {{ start.minute }}, "toHour": {{ end.hour }}, "toMinute": {{ end.minute }} }
                      ]
                    }
                  }
                }
              }
            }
          }
        }
      }

  tesla_api_set_iog_custom_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/time_of_use_settings"
    method: POST
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') +
          (states('input_text.tesla_access_token_part6') or '') +
          (states('input_text.tesla_access_token_part7') or '') +
          (states('input_text.tesla_access_token_part8') or '') }}
      Content-Type: application/json
    payload: >
      {
        "tou_settings": {
          "tariff_content_v2": {
            "version": 1,
            "monthly_minimum_bill": 0,
            "min_applicable_demand": 0,
            "max_applicable_demand": 0,
            "monthly_charges": 0,
            "utility": "Octopus Energy",
            "code": "OCTO-IOG-CUSTOM",
            "name": "Octopus IOG (Custom-restored)",
            "currency": "GBP",
            "daily_charges": [
              { "name": "Charge", "amount": 0 }
            ],
            "daily_demand_charges": {},
            "demand_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": { "rates": {} }
            },
            "energy_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": {
                "rates": {
                  "SUPER_OFF_PEAK": 0.07,
                  "ON_PEAK": 0.29
                }
              }
            },
            "seasons": {
              "AllYear": {
                "fromMonth": 1,
                "fromDay": 1,
                "toMonth": 12,
                "toDay": 31,
                "tou_periods": {
                  "SUPER_OFF_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": 5, "toMinute": 30 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 23, "fromMinute": 30, "toHour": 0, "toMinute": 0 }
                    ]
                  },
                  "ON_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 5, "fromMinute": 30, "toHour": 16, "toMinute": 0 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 16, "fromMinute": 0, "toHour": 19, "toMinute": 0 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 19, "fromMinute": 0, "toHour": 23, "toMinute": 30 }
                    ]
                  }
                }
              }
            },
            "sell_tariff": {
              "min_applicable_demand": 0,
              "max_applicable_demand": 0,
              "monthly_minimum_bill": 0,
              "monthly_charges": 0,
              "utility": "Octopus Energy",
              "daily_charges": [
                { "name": "Charge", "amount": 0 }
              ],
              "demand_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": { "rates": {} }
              },
              "energy_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": {
                  "rates": {
                    "SUPER_OFF_PEAK": 0.00,
                    "ON_PEAK": 0.00
                  }
                }
              },
              "seasons": {
                "AllYear": {
                  "fromMonth": 1,
                  "fromDay": 1,
                  "toMonth": 12,
                  "toDay": 31,
                  "tou_periods": {
                    "SUPER_OFF_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": 5, "toMinute": 30 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 23, "fromMinute": 30, "toHour": 0, "toMinute": 0 }
                      ]
                    },
                    "ON_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 5, "fromMinute": 30, "toHour": 16, "toMinute": 0 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 16, "fromMinute": 0, "toHour": 19, "toMinute": 0 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 19, "fromMinute": 0, "toHour": 23, "toMinute": 30 }
                      ]
                    }
                  }
                }
              }
            }
          }
        }
      }
```

- Manually run the two automations to ensure the helper input_texts are all pre-populated before use.
