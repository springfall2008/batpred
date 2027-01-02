# Output data

Each time Predbat runs it outputs a lot of information about the current performance of your solar/battery system and the predicted load, PV, cost, CO2, car charging, etc.

This section of the documentation explains the different output and logging data that Predbat produces and gives an overview of how to display that information within Home Assistant.
There can never be a single Predbat dashboard that suits every user, so instead Predbat gives a starter set of displays that can be adapted to your individual needs.

## Web interface

The [Predbat Web Interface](web-interface.md) provides an easy to use way to see and change different aspects of your Predbat system including viewing the current plan, adjusting the configuration, viewing the charts, checking your apps.yaml and viewing the logfiles.

![image](images/web-interface-plan-view.png)

## Displaying output data

Each Predbat configuration item is named *input_number.predbat_xxx*, *switch.predbat_yyy* or *select.predbat_zzz* depending on the control type.

### Creating a simple Predbat dashboard

Each time Predbat runs it auto-generates a dashboard with the filename **predbat_dashboard.yaml** that can be used as a starter for your own Predbat dashboard.
Depending on how you installed Predbat this predbat_dashboard.yaml file will be held in one of three different directories in Home Assistant:

- if you have used the [Predbat app installation method](install.md#predbat-app-install), it will be in the directory `/app_configs/6adb4f0d_predbat/`,

or,

- with the deprecated [HACS, Appdaemon app then Predbat installation method](install.md#predbat-installation-into-appdaemon), it's `/config/appdaemon/apps/batpred/config/`.

You will need to use a file editor within Home Assistant (e.g. either the File editor or Studio Code Server apps) to open
the predbat_dashboard.yaml file - see [editing configuration files within Home Assistant](install.md#editing-configuration-files-in-home-assistant) if you need to install an editor.

Once opened, select and copy all the contents of the `predbat_dashboard.yaml` file and add the contents to a new dashboard page:

- Go to Settings/Dashboards, double click an existing dashboard name or 'Add Dashboard'/'New dashboard from scratch'/enter a name/click Create, then double click the newly created dashboard

- Click the pencil icon in the top right corner, click the lower dashed box (Create section), click the solid blue boxed plus symbol to 'Add card', scroll down the list of cards to the bottom and click 'Manual',
delete all the template card configuration and paste the contents of the `predbat_dashboard.yaml` file copied earlier, then 'Save' and 'Done' in the top right.

This will give you a simple Predbat control and output dashboard that you can then resequence and customise as you wish.

![image](images/output_data_dashboard_sample.png)

### Creating a compact Predbat control dashboard

You can also create a dashboard page that's dynamically generated to automatically include all the Predbat control and output entities,
so when new entities are added in future Predbat releases, you don't have to edit the dashboard.

Firstly you need to install two front-end (Dashboard) components from the [Marketplace](install.md#hacs-and-the-marketplace) (or from HACS on Home Assistant 2026.10 or older):

- Auto Entities ([https://github.com/thomasloven/lovelace-auto-entities](https://github.com/thomasloven/lovelace-auto-entities))
automatically generates a list of entities that match a wildcard expression
- Lovelace Collapsable Cards ([https://github.com/RossMcMillan92/lovelace-collapsable-cards](https://github.com/RossMcMillan92/lovelace-collapsable-cards))
wraps the entity lists within a drop-down toggle

Installation steps on Home Assistant 2026.11 or newer, using the Marketplace:

- Go to **Settings** → **Marketplace**
- Select **Add from link** in the upper-right corner, enter `https://github.com/RossMcMillan92/lovelace-collapsable-cards` under 'GitHub link' and select **Add**
(if asked for the Type, choose 'Dashboard' and select **Add** again)
- Open the 'collapsable cards' repository page, select **Install**, check the version and select **Install** again
- Search for 'auto-entities', open its repository page, then select **Install** and **Install** again
- Reload your browser to load the new dashboard resources

Installation steps on Home Assistant 2026.10 or older, using HACS:

- Click the HACS icon on the left-hand side panel
- Click the three dots in the top right corner then 'Custom Repositories'
- Paste (or type) in the following repository name `https://github.com/RossMcMillan92/lovelace-collapsable-cards`, choose Type 'Dashboard', and click Add
- Close the Custom Repositories dialogue
- Click 'Explore & Download Repositories'
- Search for 'collapsable cards', click the name of it, check it's the right one, click 'Download', 'Download' again, then 'Reload'
- Click 'Explore & Download Repositories' again, search for 'auto-entities', then 'Download', 'Download', 'Reload'

Now create the dynamic dashboard:

- Go to Settings/Dashboards, double click an existing dashboard or 'Add Dashboard'/'New dashboard from scratch'/enter a name/click Create, then double click click the new dashboard
- Click the pencil icon in the top right corner, then the plus symbol on the far right of the next row to create a new View
- Enter a title of the View, then Save
- Click the pencil icon in the top right corner, click the lower dashed box (Create section), click the solid blue boxed plus symbol to 'Add card', scroll down the list of cards to the bottom and click 'Manual',
delete all the template card configuration and copy/paste the following YAML into the dashboard and click 'Save':

```yaml
type: vertical-stack
title: Predbat 🦇
cards:
  - type: entities
    entities:
      - entity: predbat.status
      - type: weblink
        name: Predbat Web Console
        url: /hassio/ingress/6adb4f0d_predbat
      - entity: update.predbat_version
      - entity: select.predbat_update
      - entity: select.predbat_mode
      - entity: select.predbat_saverestore
      - entity: switch.predbat_active
  - type: custom:collapsable-cards
    title: 🔀 Control
    defaultOpen: false
    cards:
      - type: custom:collapsable-cards
        title: 🔢 Input Variables
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: input_number.predbat*
              exclude: []
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: 🔀 Switches
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: switch.predbat*
              exclude: []
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: 🔢 Selectors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: select.predbat*
              exclude: []
            unique: true
            sort:
              method: friendly_name
              numeric: false
  - type: custom:collapsable-cards
    title: '#️⃣ Sensors'
    defaultOpen: false
    cards:
      - type: custom:collapsable-cards
        title: 💷 Cost Sensors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: predbat.*cost*
                - entity_id: predbat.*rate*
                - entity_id: predbat.*metric*
              exclude:
                - entity_id: predbat.*start*
                - entity_id: predbat.*end*
                - entity_id: predbat.*duration*
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: 💷 Saving Sensors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: predbat.*saving*
              exclude:
                - entity_id: predbat.*start*
                - entity_id: predbat.*end*
                - entity_id: predbat.*duration*
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: 🕛 Time/Duration Sensors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: predbat.*start*
                - entity_id: predbat.*end*
                - entity_id: predbat.*duration*
                - entity_id: predbat.*record*
              exclude: []
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: ⚡ Power Sensors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: predbat.*soc*
                - entity_id: predbat.*energy*
                - entity_id: predbat.*load*
                - entity_id: predbat.*battery*
                - entity_id: predbat.*kw*
                - entity_id: predbat.*power*
                - entity_id: predbat.*charge*
                - entity_id: predbat.*iboost*
                - entity_id: predbat.*grid*
                - entity_id: sensor.predbat_pv*
              exclude:
                - entity_id: predbat.*savings*
                - entity_id: predbat.*start*
                - entity_id: predbat.*end*
                - entity_id: predbat.*duration*
                - entity_id: predbat.*record*
            unique: true
            sort:
              method: friendly_name
              numeric: false
      - type: custom:collapsable-cards
        title: 1️⃣ Binary Sensors
        defaultOpen: false
        cards:
          - type: custom:auto-entities
            card:
              type: entities
            filter:
              include:
                - entity_id: binary_sensor.predbat*
              exclude: []
            unique: true
            sort:
              method: friendly_name
              numeric: false
```

This will give you a compact dynamically created list of all Predbat entities which groups the entities by type and is collapsed by default to prevent screen clutter.

![image](images/output_data_dynamic_dashboard.png)

Credit @DJBenson for the code.

### Viewing the Predbat plan

- **predbat.plan_html** - A sensor that contains an HTML render of the Predbat predicted best plan, detailing import and export rates, predicted house load, solar generation, any solar clipping,
battery SoC, car and iBoost charging, and Predbat's planned charging and discharging activities.

The plan is contained in the 'html' attribute, and its recommended to [Create the Predbat Plan card](predbat-plan-card.md) as an easy way to see the plan that Predbat has created.

The sensor also contains the 'text' attribute which gives a HTML formatted brief text description of the Predbat plan, and the 'raw' attribute which repeats the plan data but in raw (unformatted) JSON format.

If you are using the Predbat app or docker then the Predbat plan can also be viewed via the ['Plan' view of the Predbat web interface](web-interface.md#plan-view), and the text description via the ['Dash' view](web-interface.md#dash-view).

### Graphing the Predbat predictions

A set of Apex Charts can also be created to see graphically what Predbat plans to do - [Creating the charts](creating-charts.md).  Renditions of the key charts can also be seen in the ['Charts' view of the Predbat web interface](web-interface.md#charts-view).

## Basic status

- **switch.predbat_active** - Automatically set by Predbat to On when Predbat is busy calculating or controlling your inverter,
or Off when Predbat is waiting for the next time it needs to perform a plan calculation update.
If you toggle this switch in Home Assistant it will force Predbat to perform an update now (useful for automations).

- **predbat.status** - Gives the current status & errors and logs any changes that Predbat makes to your inverter.
The different Predbat status values and their meanings are detailed in [what does Predbat do](what-does-predbat-do.md#predbat-status).
When a warning is reported during a plan update, the update ends by adding the state it carried out after the warning in square brackets, e.g. `Warn: ... [Exporting]`, so the status still starts with `Warn:` or `Error:`.
An update that stopped before carrying anything out shows the warning or error on its own.

![image](https://github.com/springfall2008/batpred/assets/48591903/e24914b8-93d9-4217-812a-ac25a569a52c)

predbat.status additionally has the following attributes that are automatically populated:

- **Last updated** - date and time that Predbat last updated the plan
- **Debug** - A set of arrays containing Predbat's planned charging and discharging time windows and battery limits (in kWh)
- **Version** - version of Predbat that's running
- **Error** - binary value true or false depending upon whether Predbat is in an error status or nor
- **Run state** (`run_state`) - the status the last plan update carried out, such as `Exporting` or `Demand, Hold for car`, without any warning or error text.
It stays the same while a warning is shown, and when an update stops before carrying anything out, as the inverter is still following the last one.
It is empty after a restart until the first update completes.
Use it in an automation that follows Predbat's status, e.g. `state_attr('predbat.status', 'run_state')`, rather than parsing the status text.

## Sensor data

Predbat outputs the values it read from your inverters as totals, this gives the current power flow:

- predbat.load_power - The current house load in kW
- predbat.battery_power - The current power of your battery in kW, positive when discharging and negative when charging
- predbat.pv_power - The current power of your PV system in kW
- predbat.grid_power - The current grid power flow in kW, positive when exporting and negative when importing
- predbat.solar_surplus_power - The power in kW a flexible load (a car charger, an immersion heater or anything else you can divert to) could take right now without importing or draining the battery, capped at your current PV generation. Attributes give the **grid_power**, **battery_power**, **pv_power** and **car_charging_power** it was calculated from, plus **car_charging_power_configured** and **car_charging_power_included** - see [charging from solar surplus](car-charging-solar.md#charging-from-solar-surplus)
- predbat.car_charging_power - The current power drawn by your car charger in kW. Only published when **car_charging_power** is set in `apps.yaml`, or wired up automatically by a supported charger integration (Ohme, myenergi Zappi, Wallbox, Hypervolt, GivEnergy EV charger, AlphaESS or the Predbat gateway) - see [car charging](car-charging.md#configure-appsyaml-for-your-car-charging)

## Baseline data

Predbat outputs the following sensors to predict what your battery is expected to do *over the forecast_hours duration of the plan* with no changes made by Predbat.
This is considered to be the 'baseline' plan:

NB: All of Predbat's forecasts are from midnight today to the forecast_hours duration (set in `apps.yaml`) into the future and shouldn't be confused with 'today' figures.

e.g. predbat.pv_energy is the actual PV energy from midnight today, and for the predicted forecast_hours (typically 48) ahead
so will be much larger than sensor.solcast_pv_forecast_today which is today's Solcast PV forecast.

- predbat.battery_cycle - Predicted baseline battery cycle in kWh (total kWh processed) with attributes of the prediction every 5 minutes to the end of the plan
- predbat.battery_hours_left - The number of hours left until your home battery is predicted to run out under the baseline plan (stops at the maximum prediction time)
- predbat.car_soc - The expected charge level of your car at the end of the baseline plan. Can also be charted
- predbat.charge_end - Predicted end time of the next forced battery charging under the baseline plan
- predbat.charge_limit - Predicted baseline battery charge limit for the next charge in percent with attributes of all future battery charging times & limits
- predbat.charge_limit_kw - Predicted baseline battery charge limit for the next charge in kWh with attributes of future charging times & limits
- predbat.charge_start - Predicted start time of the next forced battery charging under the baseline plan
- predbat.duration - The duration of the prediction maximum in hours
- predbat.export_energy - Total kWh of predicted exports under the baseline plan with attributes of the predicted export kWh and their time slots
in kW per 5-minute slots to the end of the baseline plan for charting
- predbat.import_energy - Total kWh of predicted imports under baseline plan with attributes of the predicted import kWh and their time slots
- predbat.import_energy_battery - Total kWh of predicted import energy used to charge the home battery under the baseline plan
- predbat.import_energy_house - Predicted import energy used by the home under the baseline plan that is not provided by your home battery
(e.g. due to a flat battery or load above the maximum discharge rate)
- predbat.load_energy - Total kWh of predicted house load under the baseline plan with attributes of the predicted load kWh in 5-minute slots to the end of the plan
with attributes of the average instantaneous house load power in kW in 5-minute slots to the end of the plan
- predbat.metric - Total predicted cost for the baseline plan, taking account of predicted solar generation, house load, import and export rates.
Attributes contain data for charting the cost prediction in 5-minute slots to the end of the plan
- predbat.pv_energy - Predicted PV energy in kWh under the baseline plan with attributes of the predicted PV generation in kWh with time slots
- predbat.soc_kw - Predicted state of charge (in kWh) at the end of the baseline plan prediction, not very useful in itself,
but the attributes hold prediction data in 5-minute intervals which can be charted with Apex Charts (or similar)
- predbat.soc_min_kwh - Predicted lowest battery SoC value in kWh under the baseline plan with attribute of the date/time that that lowest SoC occurs at

## PV 10% Baseline data

Predbat outputs the following baseline results under the PV 10% scenario for the forecast_hours duration of the plan, these are known as the 'base10' predictions:

- predbat.base10_export_energy- Total predicted export energy in kWh for the PV 10% scenario, with attributes of the predicted export kWh and their time slots
- predbat.base10_import_energy- Total predicted import energy in kWh for the PV 10% scenario, with attributes of the predicted import kWh and their time slots
- predbat.base10_load_energy - Total predicted house load in kWh for the PV 10% scenario
- predbat.base10_metric - Total predicted cost for the PV 10% scenario, with attributes of the cost prediction in 5-minute slots to the end of the plan for charting
- predbat.base10_pv_energy - Predicted PV 10% energy in kWh with attributes of the predicted PV generation in kWh with time slots
- predbat.soc_kw_base10 - Predicted final state of charge (in kWh) of the battery,
with attributes of the predicted SoC in 5-minute time slots to the end of the plan under the PV 10% scenario, for charting

## Best Prediction data

Predbat outputs the following 'best' entities from the forecast (for the forecast_hours duration) based on the lowest cost consumption plan.
The 'best' plan in Predbat parlance is simply Predbat's lowest cost predicted plan:

- predbat.battery_cycle_best - Predicted best battery cycle in kWh (total kWh processed) with attributes of the prediction in 5-minute slots.
- predbat.battery_power_best - Sensor gives the current battery power in kW, attributes give the future prediction of battery power in 5-minute slots
- predbat.best_battery_hours_left - Predicted total number of hours of battery capacity left under the best plan
- predbat.best_charge_end - Predicted end time of the next forced battery charging under the best plan
- predbat.best_charge_limit - Predicted best battery charge limit for the next charge in percent with attributes of all future battery charging times & limits
- predbat.best_charge_limit_kw - Predicted best battery charge limit for the next charge in kWh with attributes of future charging times & limits
- predbat.best_charge_start - Predicted start time of the next forced battery charging under the best plan
- predbat.best_export_end - Predicted end time of the next forced battery export under the best plan
- predbat.best_export_limit - Predicted best battery export limit in percent (will be 0% when discharging or 100% when not)
with attributes of all future battery exports (kWh and time slots)
- predbat.best_export_limit_kw - Predicted best battery export limit in kWh
- predbat.best_export_start - Predicted start time of the next forced battery export under the best plan
- predbat.best_export_energy - Total kWh of predicted exports under the best plan, with attributes of the predicted export kWh and their time slots
- predbat.best_import_energy - Total kWh of predicted imports under the best plan, with attributes of the predicted import kWh and their time slots
- predbat.best_import_energy_battery - Total kWh of predicted import energy to charge the home battery under the best plan
- predbat.best_import_energy_house - Total kWh of predicted import energy used directly by the house under the best plan
(e.g. due to a flat battery or the house load is greater than the max discharge rate)
- predbat.best_load_energy - Total kWh of predicted house load energy in kWh under the best plan with attributes of the predicted load kWh in 5 minute slots to the end of the plan
- predbat.best_metric - Total predicted cost for the best plan, taking account of predicted solar generation, house load, import and export rates.
Attributes contain data for charting the cost prediction in 5-minute slots to the end of the plan
- predbat.best_pv_energy - Predicted PV energy in kWh under the best plan with attributes of the predicted PV generation in kWh with time slots
- predbat.best_soc_min_kwh - Predicted lowest battery SoC value in kWh under the best plan with attribute of the date/time that that lowest SoC occurs at
- predbat.car_soc_best - See [Car data](#car-data) below
- predbat.carbon_best - See [Carbon data](#carbon-data) below
- predbat.grid_power_best - The sensor gives the current grid power in kW, attributes contain future prediction of grid power in 5 minute slots.
in kW per 5 minute slots to the end of the best plan for charting
- predbat.iboost_best - See [iBoost data](#iboost-solar-diverter-data) below
- predbat.load_power_best - Gives the current house load power in kW, attributes contain the predicted house load over time.
with attributes of the average instantaneous house load power in kW in 5-minute slots to the end of the plan
- predbat.pv_power_best - Gives the current PV power in kW, attributes contain the predicted PV power in kW per 5-minute slots to the end of the best plan for charting
- predbat.pv_power_after_clipping_best - As predbat.pv_power_best, but the predicted PV power in the attributes has the solar that the plan expects to lose to the inverter or export limit taken off.
The predicted PV power is the same as in predbat.pv_power_best whenever nothing is clipped, including when the battery can take the solar above the limit.
The state is the current measured PV power, the same as predbat.pv_power_best, so use the attributes for the clipped forecast
- predbat.soc_kw_best - Predicted final state of charge (in kWh) with attributes of the predicted SoC in 5-minute time slots to the end of the best plan, for charting
- predbat.soc_kw_best_h1 - Single data point for the predicted state of charge in 1 hour (useful for calibration charts, predicted vs actual)
- predbat.soc_kw_best_h8 - Single data point for the predicted state of charge in 8 hours (useful for calibration charts, predicted vs actual)
- predbat.soc_kw_best_h12 - Single data point for the predicted state of charge in 12 hours (useful for calibration charts, predicted vs actual)

## Best PV 10% Prediction data

Predbat outputs the following best results under the PV 10% scenario for the forecast_hours duration, these are known as the 'best10' prediction:

- predbat.best10_metric - Predicted best cost in currency minor unit (pence, cents, etc) using the PV 10% solar forecast
- predbat.best10_export_energy- Predicted best export energy in kWh for PV 10%
- predbat.best10_import_energy- Predicted best import energy in kWH for PV 10%
- predbat.best10_load_energy - Predicted best load energy in kWh for PV 10%
- predbat.best10_pv_energy - Predicted best PV 10% energy in kWh
- predbat.soc_kw_best10 - As soc_kw_best but using the PV 10%, also holds minute-by-minute data (in attributes) to be charted

## In-day load adjustment data

The following sensors are used in the in-day adjustment chart - see [creating the Predbat charts](creating-charts.md) and [in-day load adjustment](customisation.md#battery-margins-and-metrics-options):

- predbat.load_energy_actual - Total kWh of house load to end of plan, energy up to 'now' taken from today's actual energy, energy after 'now' from Predbat's prediction.
`results` attributes of this actual/predicted energy in 5-minute slots from midnight today to the end of the plan for charting
- predbat.load_energy_adjusted - Total kWh of predicted house load to end of today, adjusted based on variance of today's actual load
to the predicted load (based on historical data), dampened according to input_number.predbat_metric_inday_adjust_damping.
`results` attribute contain the 5-minute slot forecasts to the end of the plan for charting, `today` attribute contains the total predicted today (same as the entity state), `today_so_far` the cumulative actual load energy consumed so far today, and `today_remaining` the remaining load energy predicted for today.
- predbat.load_energy_predicted - Total predicted kWh of house load to end of today, `results` attribute of predicted load in 5-minute slots from midnight today to the end of the plan for charting and `today`, `today_so_far` and `today_remaining` that are similar to predbat.load_energy_adjusted.<BR>
If you are using the [LoadML](load-ml.md) engine for your load prediction, Load ML only forecasts from 'now' onwards, so for the part of today that has already passed Predbat uses the predictions Load ML made at the time, read from the history of `sensor.predbat_load_ml_stats`.
That sensor's history must be kept in the Home Assistant recorder for predbat.load_energy_predicted's state and its `today`, `today_so_far` and `results` attributes together cover the whole day.
- predbat.load_inday_adjustment - the % in-day adjustment factor used to adjust Predbat's predicted load by the actual load today.
After midnight when insufficient data is available, this blends yesterday's final adjustment factor with today's developing factor:
    - **0-3 hours**: Uses 100% of yesterday's adjustment factor
    - **3-24 hours**: Blend of yesterday's adjustment factor with today's

  The percentage is the factor for now. For later slots today, the part that came from yesterday fades out on the same weights, so a slot this evening keeps less of yesterday's adjustment than a slot in the next hour.

  Additional attributes available:
    - `yesterday_adjustment`: Yesterday's final in-day adjustment factor as a percentage
    - `yesterday_weight`: The current blend weight applied to yesterday's factor as a percentage (100% until 3am, when it drops to 87.5% and then decreases steadily to 0% at midnight)
- predbat.load_heating_adjustment - the % factor that today's predicted load is moved by for the outside temperature, see [electric heating](customisation.md#electric-heating). 100% is no change. The attributes are:
    - **setting** - your **select.predbat_heat_pump** setting
    - **status** - one of `off`, `not used with this load source`, `history window too short`, `no temperature data` (followed by `, needs temperature_enable: true` when the temperature forecast is switched off), `learning`, `no heating detected`, `heating detected` or `on`
    - **applied** - whether the load forecast is changed. With the setting on `auto` this is False in this release, and the values show what would have been done
    - **share** - how strongly your load follows the temperature: 0 is not at all, around 0.8 is a typical heat pump home
    - **probability** - how likely it is, in %, that your home is heated by electricity
    - **days_learnt** - how many past days this was learnt from
    - **extra_today** and **extra_tomorrow** - the kWh added to (or, if negative, taken off) each day's forecast
    - **error_without** and **error_with** - how far each day's forecast was out on average, in kWh, over up to the last 14 days, without and with the change

## Clipping exposure data

- predbat.clip_exposure - How much solar could be lost to your inverter or export limit between now and midnight, worked out from the forecast rather than from the plan.
The state is the figure for the expected (PV50) forecast, in kWh. For each of the `pv10`, `pv50` and `pv90` scenarios the attributes give:
    - `<scenario>_window`: the time from the first to the last 5-minute step where the solar is over the limit, or empty.
    - `<scenario>_potential_kwh` and `<scenario>_potential_cost`: the solar over the limit that the battery could take at its maximum charge rate, so is lost unless the battery has room then,
      and its value at your export rate. As in the plan, the PV10 scenario charges more slowly (`charge_scaling10`).
    - `<scenario>_unavoidable_kwh`: solar over the limit that is lost even with room in the battery, because it is more than the battery can charge at.
    - `<scenario>_refill_kwh`, `<scenario>_refill_cost` and `<scenario>_refill_hours`: the solar to spare over the house load after the window, up to midnight, its value at your export rate,
      and the number of hours with solar to spare. This is what could fill the battery again if more room was made than the clipping used.
    - `<scenario>_export_rate_max_after`: the best export rate between the end of the window and midnight.

  On a hybrid inverter the limit is the smaller of `inverter_limit` and the export limit plus the house load (allowing for the inverter's loss), and the battery charges from the solar at its DC rate.
  On an AC-coupled system only the export limit plus the house load counts, since clipping by the solar inverter itself (`pv_ac_limit`) cannot be saved by the battery, which charges no faster than
  its own inverter's limit. The solar figures include the [cloud model](customisation.md#cloud-coverage-and-load-variance)'s 5-minute peaks. The load is Predbat's forecast of your house load
  and does not include planned car charging, so a car charging during the window makes the figures higher than they will be.
  The same figures are written to the log each time the plan is recalculated, for each scenario that reaches the limit.

## 'Today' energy data

The following sensor's output by Predbat give the 'today' energy readings.
They mirror input sensors fed into Predbat in `apps.yaml` and are used in the data prediction chart - see [creating the Predbat charts](creating-charts.md):

- predbat.export_energy_h0 - Mirrors the export_today sensor configured in `apps.yaml` and gives today's total kWh of export energy
- predbat.import_energy_h0 - Mirrors the import_today sensor configured in `apps.yaml` and gives today's total kWh of import energy
- predbat.load_energy_h0 - Mirrors the load_today sensor configured in `apps.yaml` and gives today's total kWh of house load energy, as measured:
it is not scaled by [load scaling](customisation.md#scaling-and-weight-options) and car charging and iBoost energy are not subtracted.
The `source` attribute says where the figure came from: `load_today`, `ge_cloud`, or `load_forecast` when no load_today sensor is configured (in which case it is a forecast, not a measurement).
Predbat uses this sensor's history to fill gaps in load_today, for example after you change to a different load sensor - see [load filtering](apps-yaml.md#load-filtering).
- predbat.pv_energy_h0 - Mirrors the pv_today sensor configured in `apps.yaml` and gives today's total kWh of generated PV energy
- predbat.soc_kw_h0 - Mirrors the soc_kwh sensor configured in `apps.yaml` and gives today's total kWh of battery state of charge (SoC).
Note that if you have configured [battery scaling](apps-yaml-advanced.md#battery-size-scaling) then soc_kw_h0 will have been scaled by the configured scaling factor

## Battery status

These sensors show how Predbat is controlling the battery and whether an export slot is active in the plan.

- binary_sensor.predbat_charging - Set to 'on' while Predbat is running a charge slot, or 'off' otherwise.
It stays on for the whole slot, whether the battery is being charged (from solar, or if that is insufficient, from grid import) or held at a level (`Freeze charging` or `Hold charging`).
To tell whether the battery is actually being charged right now, test the `run_state` attribute of `predbat.status` instead (see above), e.g. `(state_attr('predbat.status', 'run_state') or '').startswith('Charging')`
- binary_sensor.predbat_exporting - Set to 'on' when Predbat is executing an export, including Freeze Export.
It is 'off' in read-only mode and during `Hold exporting`.
  The `export_status` attribute says which sort of export Predbat is executing: 'target' for an active export, where the inverter is told
  to discharge stored capacity down to a target SoC, 'freeze' for a freeze export, where only solar surplus is exported and the stored
  capacity is held during an export slot, or 'none' when not exporting. The export icon shown next to the SoC in the Predbat Web Interface
  is coloured from this - green for an active export, amber for a freeze export. A freeze applied outside an export slot by
  [set_freeze_export_during_demand](customisation.md#freeze-export-during-demand) shows '[Freeze exporting]' in the status but leaves this sensor 'off' and
  the attribute 'none', as it is not an export slot. 'Hold exporting' (an export slot already at its target, or a target export slot while
  **switch.predbat_set_export_freeze_only** is On) is Demand mode with the battery held, so it is also 'off' and 'none'.
- binary_sensor.predbat_force_export_slot - With export control enabled, this is 'on' for the whole planned export slot, including Freeze Export.
It follows the plan, so it can stay 'on' in read-only mode or during `Hold exporting`.

Neither export sensor confirms that the battery is discharging.
The [solar EV charging example](car-charging-solar.md#example-alert-for-hypervolt-super-eco) uses a separate battery discharge sensor.

## Export trigger

- binary_sensor.predbat_export_trigger_NAME - custom binary sensors that are set to On by Predbat when more than a specified amount of energy is being exported - see [Triggers in apps.yaml](apps-yaml-advanced.md#triggers)

## Prediction window

- predbat.record - The sensor is always zero; attributes contain the time window for the current predicted plan

## Energy rate data

### Low-rate import entities

- predbat.low_rate_cost - The lowest import rate cost in currency minor unit (pence, cents, etc)
- predbat.low_rate_duration - The time duration in minutes of the next low rate slot
- predbat.low_rate_end - End time of the next low import rate slot
- predbat.low_rate_start - Start time of the next low import rate slot
- predbat.low_rate_cost_2, predbat.low_rate_end_2, predbat.low_rate_start_2 - The cost and times of the following low import rate slot
- binary_sensor.predbat_low_rate_slot - A sensor that is 'on' to indicate when there is a low energy rate import slot active, 'off' otherwise
- binary_sensor.predbat_rate_override_import / binary_sensor.predbat_rate_override_export - 'on' while the current slot's import (or export) rate is one you overrode - a manual rate, or a `rates_import_override` / `rates_export_override` in apps.yaml - 'off' otherwise. The `tag` attribute says which: `manual`, `user` (an override rate) or `increment` (an override that adds to the rate). Their recorded history is how the History view marks overridden slots on older days.

### High-rate export entities

- predbat.high_rate_export_cost - The highest export rate cost in currency minor unit (pence, cents, etc)
- predbat.high_rate_export_duration - The time duration in minutes of the next high rate slot
- predbat.high_rate_export_end - End time of the next high export rate slot
- predbat.high_rate_export_start - Start time of the next high export rate slot
- predbat.high_rate_export_cost_2, predbat.high_rate_export_end_2, predbat.high_rate_export_start_2 - The cost and times of the following high export rate slot
- binary_sensor.predbat_high_rate_export_slot - A sensor that is 'on' to indicate when there is a high export rate slot active, 'off' otherwise

### Other rate entities

- predbat.rates - The current energy import rate in currency minor unit (pence, cents, etc) with attributes of yesterday's, today and tomorrow's rates which can be charted
- predbat.rates_export - The current energy export rates in currency minor unit (pence, cents, etc) (also can be charted)
- predbat.rates_gas - The current gas rates in currency minor unit (pence, cents, etc) (also can be charted)
- predbat.cost_today - The total cost of energy so far today (since midnight) with attributes of the total cost every 5 minutes since midnight today
- predbat.cost_today_export - Same as predbat.cost_today, but for all export income since midnight today
- predbat.cost_today_import - Same as predbat.cost_today, but for all import costs since midnight today
- predbat.cost_hour - The total cost of energy averaged over the last hour
- predbat.ppkwh_today - The cost in currency minor unit (pence, cents, etc)/kWh of the house load today accounting for the change in battery level
- predbat.ppkwh_hour - The cost in currency minor unit (pence, cents, etc)/kWh of the house load averaged over the last hour, accounting for the change in battery level

## Inverter data

**sensor.predbat_inverter_config** reports the static configuration that Predbat plans against, totalled across all of your inverters.
These values are read from `apps.yaml` or from the inverters themselves, so unlike the [Predbat control settings](customisation.md) they have no entity of their own.
The sensor state is the total AC inverter limit in kW, with the rest of the detail held in the attributes:

| Attribute | Meaning |
| ----------- | --------- |
| inverter_limit | Total AC throughput limit in kW - see [inverter_limit](apps-yaml-inverter.md#inverter_limit) |
| export_limit | Total AC export limit in kW - see [export_limit](apps-yaml-inverter.md#export_limit). Note this is your inverter's power cap and is a different thing to the predbat.export_limit plan sensor |
| pv_ac_limit | Modelled AC output limit of an AC-coupled PV system in kW - see [pv_ac_limit](apps-yaml-inverter.md#pv_ac_limit) |
| site_import_limit | Whole-site grid import limit the plan works within in kW, 0 if not set - see [site_import_limit](apps-yaml-inverter.md#site_import_limit) |
| battery_rate_max_charge | Maximum battery charge rate in kW |
| battery_rate_max_charge_dc | Maximum DC (solar) battery charge rate in kW |
| battery_rate_max_discharge | Maximum battery discharge rate in kW |
| battery_rate_max_export | Maximum battery export rate in kW |
| battery_rate_min | Minimum battery charge/discharge rate in kW |
| soc_max | Total battery capacity in kWh |
| reserve | Battery reserve in kWh |
| num_inverters | Number of inverters |
| num_cars | Number of cars Predbat is planning for |
| inverter_can_charge_during_export | Whether the battery can be charged while the inverter is exporting |
| inverter_support_feedin_first | Whether your inverter's Freeze Export is a genuine "Feed-in First" mode, so PV above the export limit charges the battery rather than being clipped. Set from your inverter type, not from apps.yaml, and is only true when every inverter in the fleet supports it |
| metric_standing_charge | Daily standing charge |
| forecast_minutes | Length of the forecast horizon in minutes |
| plan_interval_minutes | Length of one slot in the plan in minutes |

The power figures are the totals across your fleet, so with two 3 kW inverters the reported inverter_limit is 6 kW.
This sensor is worth checking first when a plan looks wrong, as an incorrect inverter_limit or battery rate quietly shapes every charge and export window.

Some inverters store inverter settings in [flash memory that can have a limited number of write cycles](caution.md#flash-memory) so Predbat counts the commands that it sends to the inverter so you can keep track of this:

- predbat.inverter_register_writes is the incrementing total number of writes across all inverters

If you want to create a utility meter to record daily inverter register writes, add the following to your `configuration.yaml` (NB: the utility meter has to be defined in YAML, it cannot be configured via the HA User Interface):

```yaml
utility_meter:
  # Predbat daily inverter writes utility meter
  predbat_daily_inverter_writes:
    source: predbat.inverter_register_writes
    name: Predbat Daily Inverter Writes
    unique_id: predbat_daily_inverter_writes
    cycle: daily
```

Add a card of type 'markdown' to your dashboard to display a simple dashboard of inverter writes:

```yaml
type: markdown
content: >-
  {% set dd = ((as_timestamp(now()) - as_timestamp("2024-12-22 17:20:00"))/86400) | int %}
  {% set tw = (states('predbat.inverter_register_writes') | int) %}
  {{ dd }} days, total {{ tw }} inverter writes

  {{ states('sensor.predbat_daily_inverter_writes')|int(0) }} writes today

  Average {{ (tw / dd ) | int(0) }} writes per day
```

You'll need to change the hard-coded timestamp "2024-12-12..." to the date/time you first started counting Predbat inverter writes from to get the number of days and average writes per day correct.

*TIP:* If your inverter is ever replaced and you want to reset the inverter register writes back to zero, simply update the entity state of predbat.inverter_register_writes using Settings / Developer Tools / States and search for the entity.

## Battery data

- sensor.predbat_soc_max_calculated[_N] - Created if [automatic battery size scaling is enabled in apps.yaml](apps-yaml-advanced.md#battery-size-scaling), contains a 7 day rolling history of daily estimates of usable battery capacity, calculated from historical charging data compared to nominal capacity.

## Car data

- binary_sensor.predbat_car_charging_slot - A binary sensor indicating when to charge your car (if car planning is enabled) - which can be used in an automation
as described in [Predbat led car charging](car-charging.md#car-charging-planning).
The *planned* attribute of the binary_sensor contains details of all planned car charging activity with start and end dates and times, kWh to charge and charging cost.
Note that the start and ends are expressed in 'MM-DD HH:MM:SS" format, use the template sensor below if you want to convert these to full date format, e.g. to display on an Apex chart
- predbat.car_charging_start - The time that car charging is planned to start at, in HH:MM:SS format
- predbat.octopus_cap_used - On a tariff with the Octopus Intelligent daily cap ([octopus_slot_max](car-charging.md#planned-car-charging)), the minutes of the cap used so far in the current midday-to-midday period, leaving out the minutes Predbat saw no car charging in. Attributes give the dispatch minutes planned from now that fit what is left (*planned_minutes*), the cap (*cap_minutes*), what would still be left after them (*remaining_minutes*) and when the period started (*period_start*). It reads 0 with `octopus_slot_low_rate` off, as no dispatch is priced cheap then
- predbat.car_soc_best - Predicted charge level of your car in the best plan at the end of the plan using the proposed car charging SoC% and charge window. Can also be charted
- predbat.cost_today_car - Current cost in currency minor unit (pence, cents, etc) so far today of charging all cars, with attribute of the projected future car charging costs and slots. Predbat calculates car charging cost based upon your energy rates and the [car_charging_energy](car-charging.md#filtering-car-charging-energy-from-house-load) sensors set in `apps.yaml`
- predbat.cost_total_car - A running total in currency minor unit (pence, cents, etc) of the below cost_yesterday_car sensor, with attribute of the total in pounds
- predbat.cost_yesterday_car - A sensor that gives the total energy costs in currency minor unit (pence, cents, etc) of charging all cars for yesterday (00:00-23:59 on the previous day). The sensor is calculated from import rates and [car_charging_energy](car-charging.md#filtering-car-charging-energy-from-house-load) as per predbat.cost_today_car

See [Example Automation to separate car charging costs](car-charging-examples.md#example-separating-car-charging-costs-for-multiple-cars) if you have multiple EV's and want to separate predbat.cost_today_car into costs per car.

Template sensor to convert Predbat car charging times to full HA date format such as for displaying on an Apex chart:

```yaml
- sensor:
    - name: "PredBat Car Charging Times"
      unique_id: predbat_car_charging_times
      state: "{{ now() }}"
      attributes:
        planned_times: >
          {% set times = state_attr('binary_sensor.predbat_car_charging_slot','planned') %}
          {% set ns = namespace(erg = []) %}
          {% set delta = now().date().strftime("%Y") | int %}
          {% for time in times %}
            {% set x = strptime(time.start,"%m-%d %H:%M:%S").replace(year=delta) %}
            {% set item = { "start": x | string } %}
            {% set ns.erg = ns.erg + [item] %}
          {% endfor %}
          {{ ns.erg }}
```

## iBoost Solar Diverter data

- binary_sensor.predbat_iboost_active - A binary sensor indicating when there is excess solar and the solar diverter (e.g. iBoost, Eddi or just plain immersion heater) should be active,
can be used for automations to trigger the immersion heater boost
- input_number.predbat_iboost_today - Gives the amount of energy modelled that will be sent to the solar diverter today,
increments during the day and is reset to zero at midnight
- predbat.iboost_best - Predicted energy in kWh going into the iBoost solar diverter under the best plan

You can use the iboost_best sensor to create a custom template sensor that gives the time to next planned iBoost:

```yaml
{% set iboost_times = state_attr("predbat.iboost_best","results") %}
{% set times =  iboost_times.keys()|list %}
{% set iboost_energy =  iboost_times.values()|list  %}
{% set ni = namespace(x=0) %}
{% set data = namespace(h_bool=False) %}
{% set iboost_starts = "" %}
{% for ni in range(0,times|count()-1) if data.h_bool == false  %}
{% if iboost_energy[ni+1]-iboost_energy[ni] > 0 %}
{% set data.h_bool = true %}{{ (as_timestamp (times[ni])-as_timestamp (now()) ) / 3600 | round (0) }}
{% else %}
{% endif %}
{% endfor %}
{% if data.h_bool == false %}
{{100}}
{% endif %}
```

If no iBoost is imminent then the sensor is set to 100h, and if currently boosting it will produce a small negative answer.

Thanks to @mogons57 for the template sensor code.

## Curtailment data

Published only when **curtail_on_negative_export_price** is not **off** (see [Curtailment control sensors](customisation.md#curtailment-control-sensors)).

- sensor.predbat_curtail_export - What the plan wants done with grid export now: `off`, `filling` (AC-coupled battery still charging; export allowed above house load and planned charge) or `block` (export at zero). Attributes include `export_limit_w`, `battery_charge_w`, `soc_full_at`, `next_change` and `planned`.
- sensor.predbat_curtail_solar - What the plan wants done with solar now: `off`, `headroom` (limit PV to `pv_limit_w`, the DC minus AC charge headroom) or `off_full` (PV to 0). Attributes include `pv_limit_w`, `next_change` and `planned`.

## Carbon data

The following sensors output by Predbat give historic and predicted carbon data.
They are used in the carbon chart - see [creating the Predbat charts](creating-charts.md).

- predbat.carbon - Predicted Carbon energy in g at the end of the plan with attributes giving the breakdown of predicted Carbon impact by half hour time slots
- predbat.carbon_best - Predicted Carbon intensity in g for your home under the best plan based on grid imports, grid exports and the grid's projected carbon intensity
- predbat.carbon_now - A sensor that gives the current Grid Carbon intensity in g/kWh
- predbat.carbon_today - A sensor that tracks your home's Carbon impact today in g based on your grid import minus your grid export
- predbat.carbon_yesterday - A sensor that gives your home's total Carbon impact in g for yesterday (00:00-23:59 on the previous day)
- predbat.carbon_total - A running total in g of the above carbon_yesterday sensor, with attribute of the total in kg. Only published when **carbon_enable** is set

## Cost saving data

The following sensors output by Predbat give cost-saving data that Predbat achieved, i.e. the financial benefits of using Predbat.
They are used in the daily cost-saving and total cost-savings charts - see [creating the Predbat charts](creating-charts.md):

- predbat.cost_yesterday - A sensor that gives the total energy costs in currency minor unit (pence, cents, etc) for yesterday (00:00-23:59 on the previous day)
- predbat.savings_total_actual - A running total in currency minor unit (pence, cents, etc) of the above cost_yesterday sensor, with attribute of the total in pounds
- predbat.savings_total_predbat - A running total in currency minor unit (pence, cents, etc) of the *real* (unadjusted) saving each day, deliberately not the same figure as the below savings_yesterday_predbat sensor's own state - see the note below
- predbat.savings_total_pvbat - A running total in currency minor unit (pence, cents, etc) of the below savings_yesterday_pvbat sensor, with attribute of the total in pounds
- predbat.savings_total_soc - The simulated final SoC in kWh at the end of the most recent 'without Predbat' day simulation. This is used as the starting SoC for the next day's simulation,
  so that the simulated 'without Predbat' universe is self-consistent across days. It will differ from the actual midnight SoC tracked in the 'History' view.
- predbat.savings_yesterday_predbat - A sensor which tells you how much money Predbat saved you yesterday compared to not using Predbat,
and only charging at the lowest import rate in the 24 hour period
- predbat.savings_yesterday_pvbat - A sensor which tells you how much money you saved from using Predbat
vs not having a PV and battery system at all and all house load being met from grid import

- sensor.predbat_billing - What your supplier actually billed, published when Predbat reads your rates directly from Octopus or a Kraken supplier (EDF, E.ON Next).
The state is the most recent complete day's billed energy cost in pence (import less export, standing charge excluded); with an export meter a day only counts as complete once its export billing has been read too.
Attributes: `supplier`, `legs` (whether import and export billing were read: true, false if the last read failed, or null if not configured), `complete_until` (the end of the last billed half hour, UTC),
`days` (a summary per day: billed import and export cost and kWh, standing charge and the cost and kWh in each rate bucket) and `slots` (every billed half hour of the last week, with its rate buckets).
It is refreshed every three hours (give or take up to 27 minutes with [plan_random_delay](apps-yaml.md#plan_random_delay) set); billing usually appears one to two days after the half hour. The supplier can re-price a half hour after publishing it, so each day is read again once a day until it is five days old, and a day's figures can change until then. The attributes are too large for Home Assistant's recorder to store, so only the current value is kept.
- predbat.plan_history - The 'History' view for each of the older days in the [web interface](web-interface.md#plan-view) day picker, rebuilt once a day and again when new billing arrives. The state is the number of days available. A day that had a saving session, free electricity session, Axle event or rate override lists them in its `history_events`.

Note: predbat.savings_yesterday_predbat's own displayed state is the *adjusted* saving (it factors in the change in battery value across the day, via the `saving_adjusted` attribute), while predbat.savings_total_predbat accumulates the *real*, unadjusted `saving_real` attribute from that same sensor. This is deliberate - the running total is meant to track real money saved, not a figure that includes the battery-value adjustment - but it means the two numbers are not simply "yesterday's bar vs the running total plus that bar", and the daily figure can legitimately be negative on a day the total still rises. Both `saving_real` and `saving_adjusted` are published as attributes on predbat.savings_yesterday_predbat if you want to chart either one explicitly.

Note: The savings using Predbat are calculated by default compared to having one fixed nightly charge slot set to charge at the lowest import rate with a target of 100%
You can change the number of simulated charge slots in `apps.yaml` by setting **calculate_savings_max_charge_slots** to the number of slots to allow.
If set to 0 then Demand (ECO) mode will be used as the baseline or if non-zero then the maximum number of slots can be set (e.g. 2).

Note: The 'without Predbat' simulation is a self-consistent parallel universe — each day's starting SoC is the ending SoC of the previous day's simulation, not the actual midnight SoC.
This means the SoC shown in the 'Yesterday without Predbat' plan view can differ from what actually happened (shown in 'History').
On tariffs such as Intelligent Octopus Go where Predbat charges to a lower target than 100%, the 'without Predbat' simulation may show a higher starting SoC than reality,
because without Predbat the baseline assumes charging to 100% in the cheapest window each night.

## Power Down/Saving Session data

- predbat.octopus_event_baseline - Calculated [Octopus event baseline energy](energy-rates.md#predbats-power-down-baseline) for future events

## Marginal energy cost data

After each plan calculation Predbat runs a set of what-if simulations to determine the marginal cost per kWh in currency minor units (pence, cents, etc) of consuming extra electricity at different
levels and at different times in the upcoming forecast window. The results are published as a matrix sensor and a set of binary sensors.
The time windows start every 2 hours from now, up to 12 hours ahead by default; [marginal_forecast_hours](apps-yaml.md#marginal_forecast_hours) in `apps.yaml` extends this to at most 23 hours.

The cost is worked out against the current plan, so it includes any planned export the extra load would displace. Energy the battery would otherwise still hold at the end of the plan
is valued the same way the planner values it, so extra load the battery covers is not shown as free.

### Main matrix sensor

- **sensor.predbat_marginal_energy_costs** - The primary marginal cost sensor. State is the 1 kWh marginal cost for the current time window.
  Attributes include:
    - `matrix` - Nested dict `{kWh_level: {HH:MM: cost_p_per_kWh}}` for all simulated load levels and time windows, keyed on each window's start time in time order from now
    - `grid_import` - Dict of actual grid import rate (p/kWh) at each time window label
    - `grid_export` - Dict of actual grid export rate (p/kWh) at each time window label
    - `grid_import_now` - Current grid import rate (p/kWh)
    - `grid_export_now` - Current grid export rate (p/kWh)
    - `baseline_metric` - Internal baseline used to compute deltas: the plan's cost less the value of the energy left in the battery at the end (standing charge excluded), so it can be negative
    - `rate_now_low_consumption` - Marginal cost now for the 'low' (1 kWh) load level
    - `rate_now_med_consumption` - Marginal cost now for the 'medium' (2 kWh) load level
    - `rate_now_high_consumption` - Marginal cost now for the 'high' (4 kWh) load level
    - `rate_now_ev_consumption` - Marginal cost now for the 'EV' (8 kWh) load level

### Cheap/moderate binary sensors

For each load level name (`low`, `med`, `high`, `ev`) Predbat publishes two binary sensors based on whether the current marginal cost is cheap or moderate
relative to the import rate range over the forecast window:

- **binary_sensor.predbat_marginal_rate_now_low_is_cheap** - `on` when the marginal cost for a low (1 kWh) extra load right now is at or below the cheap threshold
- **binary_sensor.predbat_marginal_rate_now_low_is_moderate** - `on` when the marginal cost is above cheap but within the moderate threshold
- **binary_sensor.predbat_marginal_rate_now_med_is_cheap** - `on` when the marginal cost for a medium (2 kWh) extra load right now is cheap
- **binary_sensor.predbat_marginal_rate_now_med_is_moderate** - `on` when it is moderate
- **binary_sensor.predbat_marginal_rate_now_high_is_cheap** - `on` when the marginal cost for a high (4 kWh) extra load right now is cheap
- **binary_sensor.predbat_marginal_rate_now_high_is_moderate** - `on` when it is moderate
- **binary_sensor.predbat_marginal_rate_now_ev_is_cheap** - `on` when the marginal cost for an EV-scale (8 kWh) extra load right now is cheap
- **binary_sensor.predbat_marginal_rate_now_ev_is_moderate** - `on` when it is moderate

The cheap/moderate thresholds are computed relative to the import rate range over the forecast window, which can include tomorrow's rates once they are published:

- **Cheap threshold** = `rate_min × 1.2` when `rate_min` is above 0p. When it is 0p or negative (Agile plunge pricing), `rate_min + (rate_max − rate_min) × 0.05`, but never below 0p, so any marginal cost of 0p or less reads cheap; with a minimum just below or at 0p (above about −2p on a typical day), so does a cost a little above it. On a deeper plunge day the threshold is 0p. The marginal cost can sit above the slot's rate (when the extra energy would come from the battery instead), so the cheapest slot doesn't always read cheap
- **Moderate threshold** = `max(rate_max × 0.5, rate_min × 1.5)`

`rate_min` and `rate_max` are the base tariff's lowest and highest import rates, the same values as the sensor's `rate_min`/`rate_max` attributes.
Octopus free and saving sessions, Axle events and rate overrides are left out, so a free session does not drag the cheap threshold down to zero.

These binary sensors are useful in Home Assistant automations, e.g. to start an EV charge or run a dishwasher only when energy is cheap.

## Solar forecast data

The following sensors give the forecast Solar data from Solcast.
Predbat populates these sensors irrespective of whether you are using the [Predbat direct Solcast or Solcast integration method](install.md#solar-forecast-install) to get your Solar forecast,
but if you are using the Solcast integration then the Predbat sensors mirror the similarly named Solcast integration sensors so could be disabled if you so wish.

- sensor.predbat_pv_today - Tracks the PV forecast in kWh for today, attributes give the total today, remaining amount today and the half-hourly data
- sensor.predbat_pv_tomorrow - Tracks the PV forecast in kWh for tomorrow, attributes give the total today, remaining amount today and the half-hourly data
- sensor.predbat_pv_d2 - Similar to the above, but tracking the PV forecast for the day after tomorrow
- sensor.predbat_pv_d3 - PV forecast for two days after tomorrow
- sensor.predbat_pv_forecast_h0 - Tracks the PV 'power now' forecast in kW (calibrated while PV calibration is on), attributes give the 10% and 90% power now forecast
- sensor.predbat_pv_forecast_h0_uncalibrated - The PV 'power now' forecast in kW exactly as your solar provider gave it, before PV calibration and `pv_scaling`.
PV calibration measures your actual generation against its history, so [keep it in your recorder](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log).

The solar sensor attributes include:

- total - total PV forecast for the day
- total10 - total PV 10% forecast for the day
- total90 - total PV 90% forecast for the day
- totalCL - total calibrated PV forecast for the day, this is the PV forecast adjusted by Predbat based on historical forecast vs generation data. The calibration should take account of shading or panel performance issues
- remaining/remaining10/remaining90/remainingCL - forecast solar generation for the remainder of the day
- detailedForecast - a half hourly breakdown of solar forecast for the day, with similar PV estimate, 10% estimate, 90% estimate and calibrated estimate values

- binary_sensor.predbat_dawn - Set to 'on' when the current time is past dawn (forecast solar power at or above [low_power_pv_threshold_w](customisation.md#inverter-control-options)), 'off' before dawn or when no PV forecast is available. This reflects the same dawn boundary Predbat uses to split a low-power charge window at sunrise, not whether solar is producing enough to be useful right now.

## Dummy inverter sensors

Predbat can now manage different inverter types, some of which don't have all the same control characteristics. Predbat might create dummy entities for control aspects that your inverter doesn't natively support.

For example, for each Gen 1 hybrid inverter (N=0, 1, etc if there are multiple inverters), Predbat creates the following dummy inverter entities:

- sensor.predbat_ge_N_idle_end_time
- sensor.predbat_ge_N_idle_start_time
- sensor.predbat_ge_N_scheduled_discharge_enable

These sensors can be ignored and excluded from the recorder history if you wish.

## Alert data

- sensor.predbat_alertfeed_status - Gives you data on the currently active weather alert (if configured) and in the attributes a list of all active alerts with their details

## Control failure data

Predbat checks that the battery actually does what it was commanded during each Charging, Exporting (force export), Freeze charging and Freeze exporting slot.
Five minutes after an inverter enters one of these modes (for a GivEnergy Cloud inverter with `ge_cloud_status_poll_minutes` above 5, one minute longer than that interval, as its readings arrive only that often), Predbat compares the measured battery power against the rate it asked that inverter for, allowing for the battery's charge curve, temperature and solar.
If the battery stays well short of it (below 25% of that rate) or, in a freeze mode, flows the wrong way by more than 200W, for three readings in a row, the slot is counted as a control failure.
Near the end of a charge, where the battery's charge curve at the current state of charge is half or less of the curve's peak at the current battery temperature, the curve is only an estimate of what the battery will take, so falling short of it is not evidence the command was ignored: there a charge only fails if it has stalled (below 50W). This depends on the shape of the curve, not on the charge rate Predbat wrote. A cold battery limited at every state of charge is still judged at 25% of its limited rate.
Each failed slot logs one warning and is counted once, however long it lasts.
Nothing is checked in read-only mode, while an inverter is calibrating, after the slot has ended, or when the inverter's battery power sensor cannot be read.

- **predbat.control_failures** - the number of failed slots in the last 24 hours. The `events` attribute lists recent failures (inverter, mode, slot times, requested and measured power, and how many minutes the battery was not following the command) and `by_mode` breaks the count down by mode.
- **predbat.control_failures_total** - the lifetime count of failed slots, suitable for Home Assistant long-term statistics.

Common causes are an inverter app or schedule overriding Predbat's mode, a battery management system limiting the charge or discharge rate, a command that never reached the inverter, or a cloud integration that reports battery power several minutes late.
The same data is shown in the Control Failures section of the [Metrics view](web-interface.md#metrics-view), and under **Control failures** on the modern interface's Dashboard. The Dashboard shows that section when there is a failure from the last 24 hours; otherwise select **All metrics** to see it.

## Inverter balancing data

With two or more inverters, Predbat publishes what [inverter balancing](customisation.md#balance-inverters) is doing each time it runs. That is once a minute while it is switched on, and with each plan run otherwise. There is no sensor for a single inverter.

- **sensor.predbat_balance_inverters** - the number of inverters balancing is holding right now (holding back their charge or discharge rate). Attributes:
    - `status` - `off` (balancing switched off), `read_only`, `calibrating`, `balanced` (running, nothing held) or `holding`.
    - `fleet_direction` - whether the batteries should be `discharge`ing (covering the house) or `charge`ing (soaking up spare solar), as balancing judged it, together with the `spread_percent` between the fullest and emptiest battery and the `spare_pv_w` it judged on.
    - `inverters` - one entry per inverter with its `soc_percent`, `charge_hold` and `discharge_hold`, and any rate it has learned that inverter can really deliver (`charge_ceiling_w` / `discharge_ceiling_w`, with their age in minutes). A hold is `soc` (SoC balancing), `cross_charge` (caught charging from, or discharging into, the other batteries) or `cross_charge_latched` (kept from an earlier pass while the batteries keep their direction).
    - `holds_24h`, `releases_24h`, `cross_charges_caught_24h` and `ceilings_learned_24h` - what balancing has done in the last 24 hours, counted by the hour.
    - `events` - the ten most recent holds, releases and learned ceilings, with their times.
    - `history` - the hourly counts behind those totals. After a restart, Predbat reads `history` and `events` back from this sensor (from Home Assistant's history if Home Assistant restarted too) and carries on counting, so the totals survive a restart.

A steady stream of holds and releases in the same direction is balancing flapping, and each one is a register write. A high `cross_charges_caught_24h` usually means the inverters disagree with each other about the grid reading, so one keeps charging from another. A learned ceiling well below the battery's rate is usually a cold battery or a BMS limit.

## Predbat Logfile

Predbat writes detailed logging, status and progress activity information to a logfile as it runs and so this file should be checked if **predbat.status** reports an error,
or if you want to verify that Predbat is running OK.

There is a lot of output in the logfile, this is normal!

If you are using the Predbat app then the logfile can easily be viewed via the 'Log' tab of the [Predbat web interface](web-interface.md#log-view).

To directly view the physical logfile, it can be found in one of three different directories in Home Assistant with slightly different filenames depending on how you installed Predbat:

- if you have used the [Predbat app installation method](install.md#predbat-app-install), the logfile will be `/app_configs/6adb4f0d_predbat/predbat.log`,

- if the original (but now deprecated) [HACS, Appdaemon app then Predbat installation method](install.md#predbat-installation-into-appdaemon), it's `/homeassistant/appdaemon/appdaemon.log`, or

- if the (also deprecated) combined AppDaemon/Predbat app installation method was used, it's `/app_configs/46f69597_appdaemon-predbat/predbat.log`.

You will need to use a file editor within Home Assistant (e.g. either the File editor or Studio Code Server apps)
to view Predbat's logfile if you are not using the Predbat app.
See [editing configuration files within Home Assistant](install.md#editing-configuration-files-in-home-assistant) if you need to install an editor.

## Automated monitoring that Predbat and GivTCP are running OK

With Predbat performing an important function, managing your battery charging and discharging to best reduce your electricity bills,
you may find these automations useful to monitor that everything is running OK, and if not, to try restarting the failing app, and raise an alert on your mobile device running the Home Assistant Companion app.

Two monitors are provided, one for Predbat and one for GivTCP (for GivEnergy inverters).  Both monitors are written on the basis that Predbat/GivTCP are running as apps within the Home Assistant Supervisor.
If you are running Predbat within Docker then the automation won't work as written.

The GivTCP monitor is for use with a GivEnergy inverter, if you have a different inverter type then you may be able to use the GivTCP monitor as a basis for developing a similar inverter-specific error detection automation for your inverter.

To create a new automation:

- Settings / Automations & Scenes
- Create Automation / Create new Automation
- Three dots (top right corner) / Edit in YAML
- Delete the existing (template) automation code and copy/paste the supplied automation code below

### GivTCP Activity Monitor

This automation will raise an alert if any of the following occur:

- The inverter goes offline for more than 15 minutes
- No last_updated_time received from the inverter for more than 15 minutes
- Inverter temperature less than 5 degrees for more than 15 minutes (should never happen)
- The battery goes offline to the inverter for more than 15 minutes
- GivTCP app is not running
- Mosquitto broker app is not running

The script will need to be customised for your inverter ID, battery ID and mobile details,
and can be extended for multiple inverters and batteries by duplicating the triggers and adding appropriate battery and inverter IDs.

```yaml
alias: GivTCP activity monitor
description: Alert when communications to GivTCP have ceased for 15 minutes
triggers:
  - trigger: state
    entity_id: sensor.givtcp_<inverter id>_last_updated_time
    to: "null"
    for:
      minutes: 15
    variables:
      alert_text: No GivTCP update received from inverter <id>
      restart_app: GivTCP
  - trigger: state
    entity_id:
      - sensor.givtcp_<inverter id>_status
    from: online
    for:
      minutes: 15
    variables:
      alert_text: No GivTCP update received from inverter <id>
      restart_app: GivTCP
  - trigger: numeric_state
    entity_id:
      - sensor.givtcp_<inverter id>_invertor_temperature
    for:
      minutes: 15
    below: 10
    variables:
      alert_text: No GivTCP update received from inverter <id>
      restart_app: GivTCP
  - trigger: state
    entity_id:
      - sensor.givtcp_<battery id>_battery_cells
    to: unknown
    for:
      minutes: 15
    variables:
      alert_text: Battery <battery_id> is offline to GivTCP
      restart_app: GivTCP
  - trigger: state
    entity_id:
      - binary_sensor.givtcp_running
    to: "off"
    for:
      minutes: 15
    variables:
      alert_text: GivTCP app is not running
      restart_app: GivTCP
  - trigger: state
    entity_id:
      - binary_sensor.mosquitto_broker_running
    to: "off"
    for:
      minutes: 15
    variables:
      alert_text: Mosquitto Broker app is not running
      restart_app: Mosquitto
actions:
  - action: notify.mobile_app_<your mobile device id>
    alias: Send a notification
    data:
      title: GivTCP communication issue
      message: |
        {{now().strftime('%-d %b %H:%M')}} ISSUE:
        {{ alert_text }} for the past 15 minutes, restarting
        {{ restart_app }}
      data:
        visibility: public
        persistent: true
        push:
          sound:
            name: default
            critical: 1
            volume: 0.8
          sticky: true
          color: red
  - choose:
      - conditions:
          - condition: template
            value_template: "{{ restart_app == 'GivTCP' }}"
        sequence:
          - alias: Restart GivTCP app
            action: hassio.app_restart
            data:
              app: 533ea71a_givtcp
      - conditions:
          - condition: template
            value_template: "{{ restart_app == 'Mosquitto' }}"
        sequence:
          - alias: Restart Mosquitto app
            action: hassio.app_restart
            data:
              app: core_mosquitto
trace:
  stored_traces: 20
mode: single
```

The last two triggers (GivTCP and Mosquitto running) trigger if any of these apps that Predbat is dependent upon are not running.
You will need to enable a binary sensor for each app to be able to use these triggers in the automation:

- Navigate to Settings / Devices and Services / Devices and search for 'GivTCP'
- Click on the GivTCP app, and under 'Sensors', click 'XX entities not shown'
- Click the 'Running' sensor, then the cogwheel, and Enable the sensor

Repeat these steps for the 'Mosquitto' app.

As an extension to the above, if you don't want the automation to restart the failing app and instead just send an alert that there is a problem, delete the 'choose' code above.
Restarting GivTCP does however lose the current GivTCP log-in Home Assistant.

NB: If you are using GivTCP v2 rather than v3, replace the '533ea71a_givtcp' with 'a6a2857d_givtcp'.

### Predbat Error Monitor

This automation will raise an alert if Predbat's status turns to *Error* for more than 5 minutes.

In normal operation, Predbat will automatically run and update its plan and forecast every 5 minutes. If the automation detects that Predbat has not done this for 20 minutes,
then an alert will be raised and the automation will restart the Predbat app to try to resolve a 'hung Predbat' issue.

In the same way for the GivTCP and Mosquitto apps above, the last trigger requires you to enable a binary sensor that detects that the Predbat/AppDaemon app is running.
Follow the same steps to enable the binary sensor for either the 'Predbat' or (deprecated) 'AppDaemon' app depending on which Predbat installation method you followed.

The script will need to be customised for your mobile details.

```yaml
alias: Predbat error monitor
description: Alert when Predbat has raised an exception
trace:
  stored_traces: 50
triggers:
  - trigger: template
    alias: Predbat status contains 'Error' for 10 minutes
    value_template: "{{ 'Error' in states('predbat.status') }}"
    for:
      minutes: 10
    variables:
      alert_text: >-
        Predbat status is {{ states('predbat.status') }}, error={{
        state_attr('predbat.status', 'error') }}
  - trigger: template
    alias: Predbat status contains 'unable to read REST data' for 10 minutes
    value_template: "{{ 'unable to read REST data' in states('predbat.status') }}"
    for:
      minutes: 10
    variables:
      alert_text: >-
        Predbat status is {{ states('predbat.status') }}, error={{
        state_attr('predbat.status', 'error') }}
  - trigger: state
    alias: Predbat is in error status for 10 minutes
    entity_id: predbat.status
    attribute: error
    to: "true"
    for:
      minutes: 10
    variables:
      alert_text: >-
        Predbat status is {{ states('predbat.status') }}, error={{
        state_attr('predbat.status', 'error') }}
  - trigger: state
    alias: Predbat components are in error status for 10 minutes
    entity_id: binary_sensor.predbat_components_healthy
    to: "off"
    for:
      minutes: 10
    variables:
      alert_text: >-
        Predbat components are unhealthy, {{
        state_attr('binary_sensor.predbat_components_healthy', 'error_count') }}
        of {{ state_attr('binary_sensor.predbat_components_healthy',
        'active_count') }} in error status, restarting
      restart_predbat: "Y"
  - trigger: state
    alias: Predbat status.last_updated has not changed for 20 minutes
    entity_id: predbat.status
    attribute: last_updated
    for:
      minutes: 20
    variables:
      alert_text: >-
        Predbat last_updated=' {{
        state_attr('predbat.status','last_updated')|as_timestamp|timestamp_custom('%a
        %H:%M') }}', unchanged for 20 mins; Status='{{ states('predbat.status')
        }}', restarting
      restart_predbat: "Y"
  - trigger: state
    alias: predbat_active stuck on for 20 minutes
    entity_id:
      - switch.predbat_active
    for:
      minutes: 20
    variables:
      alert_text: Predbat active has been stuck on (updating the plan) for 20 minutes, restarting
      restart_predbat: "Y"
  - trigger: template
    alias: Predbat entities not populated for 20 minutes
    value_template: "{{ states('predbat.plan_html') == 'unknown' }}"
    for:
      minutes: 20
    variables:
      alert_text: >-
        Predbat plan is unknown for 20 minutes, possibly failed on startup,
        restarting
      restart_predbat: "Y"
  - trigger: state
    alias: Predbat app not running for 15 minutes
    entity_id: binary_sensor.predbat_running
    to: "off"
    for:
      minutes: 15
    variables:
      alert_text: Predbat app is not running, restarting
      restart_predbat: "Y"
  - alias: "Heartbeat: check Predbat has populated output entities OK"
    trigger: time_pattern
    minutes: /30
    id: heartbeat
actions:
  - alias: Heartbeat, check Predbat output variables are populated
    if:
      - condition: trigger
        id:
          - heartbeat
    then:
      - if:
          - condition: template
            value_template: "{{states('predbat.plan_html') == 'unknown' }}"
        then:
          - variables:
              alert_text: >-
                Predbat has not populated its output entities, possibly failed
                on startup, restarting
              restart_predbat: "Y"
        else:
          - stop: "Heartbeat check: Predbat plan is populated, all is OK"
  - action: notify.mobile_app_<your mobile device id>
    alias: Send alert message
    data:
      title: Predbat status issue
      message: |
        {{now().strftime('%-d %b %H:%M')}} ISSUE:
        {{ alert_text }}
      data:
        visibility: public
        persistent: true
        push:
          sound:
            name: default
            critical: 1
            volume: 0.8
        sticky: true
        color: red
  - if:
      - condition: template
        value_template: "{{ restart_predbat == 'Y' }}"
    then:
      - action: hassio.app_restart
        data:
          app: 6adb4f0d_predbat
        alias: Restart Predbat app
mode: single
```

NB: If you are using AppDaemon rather than the Predbat app, replace '6adb4f0d_predbat' with 'a0d7b954_appdaemon' and change 'binary_sensor.predbat_running' to 'binary_sensor.appdaemon_running'.

An error alert looks like this:

![image](images/predbat-status-issue.png)
