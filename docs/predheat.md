# Predheat

Predheat attempts to model water-based central heating systems based on a boiler or a heat pump.

Further details can be found in the [Predheat YouTube video](https://youtu.be/_-KIQen67zI)

## Operation

The app runs every 5 minutes (by default) and will automatically update its prediction for the heating system for the next period, for `forecast_days` days (48 hours by default; longer forecasts depend on available weather data).

The inputs are as follows

- An external temperature sensor, can be a real one or one created by an Internet service
- An internal temperature sensor, ideally from your home thermostat
- A thermostat target-temperature sensor with historical setpoint data.
- A heating energy sensor in kWh (not strictly required but needed to plot historical usage and calibrate)
- The flow temperature setting of your heating, can be static or a sensor
- Your current energy rates, either from the Octopus Energy plugin or hand-typed into the configuration
- Some data about your home that you have to figure out for yourself and calibrate.

The outputs are:

- Prediction of the internal house temperature going forward, including times when the heating will be active
- Your predicted energy usage and costs. The energy usage, if electric, can also be connected to Predbat to help you project your home battery usage.

Future versions will also offer Predbat to run in master mode, controlling your home's heating in the same way as a smart thermostat (e.g. Nest)

## Installation guide

Predheat is now part of Predbat, you will need to configure it using `apps.yaml` and then enable it by turning on **switch.predbat_predheat_enable**

Configuring the `predheat` section of `apps.yaml` on its own only makes Predheat start up, it does not make it run.
Until the switch is turned on you will see `Predheat: Startup` and `Predheat: Next run time will be ...` in the log
followed by `Predheat: Disabled - turn on switch.predbat_predheat_enable to run it`, and no `predheat.*` entities
will be created. Once the switch is on the log shows `Predheat: Enabled via switch.predbat_predheat_enable ...` and
then a `Predheat: update at ...` line for each run. If you turn the switch on in Home Assistant but the log still
says Predheat is disabled, then Predbat did not receive the switch change - toggle it from Predbat's own web
interface instead and check the log for a `switch_event: switch.predbat_predheat_enable` line.

### Weather install

You will need a weather forecast service available in Home Assistant for Predbat to be able to forecast heating demand based on the weather forecast.

You should be able to use any weather service, the [Met Office integration](https://www.home-assistant.io/integrations/metoffice) is known to work with Predheat as is the [Open Weather Map integration](https://www.home-assistant.io/integrations/openweathermap).

If you are using OpenWeather then you will need to create an OpenWeather account and then register for a [One Call API subscription plan](https://openweathermap.org/price). This does need a credit/debit card but won't cost anything.
You get 1000 API calls a day for free, so edit your limit in the account to 1000 to avoid ever being charged.

Then add in the Home Assistant service and connect up your API key to obtain hourly weather data.

### Charts

The three charts in the Predheat Apex Charts template (see below) are also built into Predbat's web interface.
When the `predheat` section is in `apps.yaml` and **switch.predbat_predheat_enable** is on, the [Charts view](web-interface.md#charts-view) lists three more charts:

- **PredHeat** - the internal, external, target and volume temperatures and the heating energy so far today, with Predheat's predictions of each and the predicted heat-to temperature
- **PredHeatCost** - the heating cost so far today and Predheat's predicted cost
- **PredHeatCalibration** - Predheat's internal temperature predictions made 1, 2 and 8 hours ahead and its energy predictions made 1 and 8 hours ahead, each drawn at the time it forecast, against the actual values since midnight yesterday

These need no Apex Charts card. If you would rather have the charts on a Home Assistant dashboard, use Apex Charts as described below.

### Apex Charts install

Install Apex Charts from the [Marketplace](install.md#hacs-and-the-marketplace) (or HACS on Home Assistant 2026.10 or older): <https://github.com/RomRider/apexcharts-card>

There is a template of [example_Predheat charts](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/example_chart_predheat.yaml_template) you can use.

Create a new Apex chart for each chart in this template and copy the YAML code into the chart.

## Configuration guide

There are two ways to configure your system. Both change the `predheat` section of `apps.yaml`, so you can switch between them:

- In the modern web interface, open **Configuration** > **Predheat**. See [Change the settings in the web interface](#change-the-settings-in-the-web-interface).
- Edit `apps.yaml` yourself, as described below.

The rest of this page explains how to work out each value, and applies to both.

### Change the settings in the web interface

The **Predheat** page lists every setting with a short description and its default. The search button beside a sensor finds it by name.
Change as many settings as required, then press **Save**. They are all written to `apps.yaml` together and Predbat restarts once.
If any value is not valid, nothing is saved and the page marks what to correct.

- Leave a setting empty to remove it from `apps.yaml` and use its default.
- Most settings that take a number can also take a Home Assistant entity, such as `number.boiler_flow_temperature`.
- To set Predheat up for the first time, choose the weather forecast and the outdoor and indoor temperature sensors, fill in what you know about your heating, turn **Predheat** on at the top and press **Save**.
- Anything else in the `predheat` section is left as it is, and so are your comments, except any inside a list or a table, such as **weather_compensation**, when you change it. The previous file is kept as `apps.yaml.backup`.

### What Predheat has worked out

While Predheat is on, the top of the **Predheat** page shows what it knows. A card is left out when there is no sensor for it.

- **COP** - the heat pump's measured efficiency over recent days and today. It needs **heat_delivered**.
- **SCOP** - the seasonal COP, which is the same over up to a year, from the long-term statistics Home Assistant keeps for sensors with a state class. It counts only the days that both **heat_delivered** and **heating_energy** have, needs 30 of them, and becomes a true seasonal figure once it covers a whole heating season.
- **Energy today** and **Cost today** - so far, and expected by midnight.
- **Indoors** - the temperature now, and expected in 8 hours.
- **Outdoors** - the temperature now, and the lowest forecast for the next 24 hours.
- **Heating circuit water** - the temperature of the water going round the radiators or underfloor heating, estimated when **volume_temp** is not set.
- **Hot water** - the temperature of your hot water cylinder. It needs **hot_water_temperature**.

### Work out settings from your data

Some of these settings are hard to know, but can be worked out from what your sensors have recorded. Save your sensors first, then press **Work out from my data** on the **Predheat** page.
Tick the values you want and press **Use selected** to fill them in. Nothing is changed until you save.

| Setting | How it is worked out | Sensors it needs |
| ------- | -------------------- | ---------------- |
| Heat loss (**heat_loss_watts**) | The average heat going into the house, plus **heat_gain_static**, divided by the average difference between indoors and outdoors. With five or more days, each day is worked out and the middle one is used. Days with the heating off are left out | **heat_delivered**, or **heating_energy** with **heating_cop** set |
| Heating curve (**weather_compensation**) | A straight line through the flow temperature at each outdoor temperature while the heating was on | **flow_temp** as a sensor, and **heating_active** or one of the energy sensors |
| Radiator output (**heat_output**) | The rating that gives out that much heat at the water and room temperatures there were. Hot water runs are left out when **heating_active** is set | **volume_temp**, and the same energy sensors as heat loss |

- It reads up to 10 days of history, which is what Home Assistant keeps by default, and needs at least 3. If a setting can't be worked out, the page says why.
- A few unusual days, when sun, cooking or visitors did much of the heating, can make the heat loss too low. The reason shown with it gives the range from day to day: if that is wide, try again after more ordinary days.
- For the heating curve, point **flow_temp** at the flow temperature your controller is aiming for, if there is a sensor for it. In mild weather a heat pump at its lowest output can run hotter than its target, so the measured flow temperature gives a curve that is too high and too flat.
- The heat loss includes the help you get from the sun, people and appliances, so it is lower than a survey would give. That is what the forecast needs. Work it out again as the seasons change.
- The energy sensors should leave out hot water. If they can't, choose a **heating_active** sensor that is on only for central heating, and energy used at other times is ignored. This needs energy sensors that update every few minutes: one that updates hourly can count heating and hot water in the same reading, which makes the heat loss too high.

### Edit apps.yaml

Copy the following [predheat.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/predheat.yaml) template and append it to the end of Predbat's `apps.yaml`, after your existing inverter/battery configuration.

Predheat works in °C internally. Temperatures that come from Home Assistant entities - the weather forecast, **external_temperature**, **internal_temperature**,
**target_temperature**, and **flow_temp** or **volume_temp** when they point at a sensor - are converted from each entity's unit (°F or K), so °F sensors
work and can be mixed with °C ones. An entity with no unit, such as a template sensor or helper without one, is read in Home Assistant's unit as your weather entity reports it.
Temperatures you type in as numbers (**flow_temp**, **volume_temp**,
**hysteresis**, **hysteresis_off**, **flow_difference_target**, **heating_limit**, **weather_compensation_setpoint**, **emitter_rating_delta**, the **weather_compensation** curve) are in °C, and **heat_loss_degrees** and **heat_loss_watts** are per °C.
The temperatures Predheat publishes (predheat.internal_temp and so on) are in the unit of your internal temperature sensor, or Home Assistant's if it has none.
If they change to °F after an update, Home Assistant may report a one-off change of unit for their long-term statistics, which you can fix in Developer Tools > Statistics.

Set the mode (**mode**) to 'gas' or 'pump' depending on if you have a gas boiler or heat pump.

Set the external temperature sensor (**external_temperature**) either to a real sensor or create one from the open weather map by adding this sensor to your `configuration.yaml` file for HA:

```yaml
template:
  - sensor:
    - name: "external_temperature"
      state_class: measurement
      unit_of_measurement: '°C'
      state: >
        {{ state_attr('weather.openweathermap', 'temperature') }}
```

Earlier versions of this page gave this sensor `unit_of_measurement: 'c'`, which Predheat reads as °C. If your Home Assistant uses °F, the weather entity's
temperature is in °F, so remove that line from your template to have it read in Home Assistant's unit instead.

Set **internal_temperature** to point to one or more internal temperature sensors, if you have a heating thermostat then ideally link it to this or to a sensor at least in a similar area of the house.

The **weather** configuration points to the Open Weather Map sensor by default so should work as-is.

Set **target_temperature** to a sensor recording your thermostat setpoint. Predheat forecasts future targets using historical setpoints from **days_previous** (seven days ago by default), rather than reading the actual upcoming thermostat schedule. Manual overrides and recent schedule changes can therefore produce misleading forecasts. The current history-reading code expects an entity ID, not a fixed numerical temperature. If no target-temperature history is available, Predheat uses 21.5°C as the fallback setpoint.

Set **smart_thermostat** to True if your thermostat starts the boiler ahead of time for the new target temperature or False for regular options.
When enabled, Predheat models each rise in the historically inferred target temperature over the forecast as a pre-heat: it works out how long the heating takes to reach the new target, using only the heating period the rise belongs to (until the target next falls below the new value), and raises the target that much earlier.
If the new target is not reached within its heating period the pre-heat starts as early as permitted, which is **smart_thermostat_max_minutes** when set or otherwise the length of that heating period.
A pre-heat never lowers a higher target that is already scheduled, and never starts before the previous rise.

Set **smart_thermostat_max_minutes** to the longest lead time, in minutes, that Predheat will model before a setpoint rise, which should be the longest early start your thermostat makes.
It applies to every pre-heat window. When it is not set, or is not a finite number, the pre-heat lead time is not capped.
Some thermostats only limit how early they pre-heat during the night, in which case set it to cover the longest daytime early start, or leave it unset.
For example, for a thermostat that starts heating up to 60 minutes early:

```yaml
  predheat:
    smart_thermostat: True
    smart_thermostat_max_minutes: 60
```

Set **heating_energy** to a cumulative kWh sensor measuring energy consumed by the boiler or heat pump, rather than instantaneous power or delivered thermal energy. Choose one that leaves out hot water if you can, as Predheat doesn't model it. Use **heating_energy_scaling** where a unit conversion or correction is required.
You can also comment this line out if you don't have a sensor, but no historical cost information will be produced.

Now you need to make a list of all your radiators in the house, measure them and look up their BTU output at Delta 50 and their volume in Litres. The links below may be useful for various standard radiators:

- <https://www.bestheating.com/milano-kent-straight-chrome-heated-towel-rail-various-sizes-91119>
- <https://www.bestheating.com/milano-compact-type-11-single-panel-radiator-multi-sizes-available-74174>
- <https://www.bestheating.com/milano-compact-type-22-double-panel-radiator-multi-sizes-available-74176>
- <https://www.bestheating.com/milano-compact-type-21-double-panel-plus-radiator-multi-sizes-available-74175>

Add up all the BTUs and divide by 3.41 to gain the heat output in Watts and set that in **heat_output** configuration option.

Heat pump designs often quote radiators at the design water temperatures instead, such as 45°C flow and 40°C return. (The 5°C between them is sometimes written as Delta T5.) Don't use that total on its own, as Predheat would take it for a Delta 50 figure and forecast far too little heat.
Set **emitter_rating_delta** to how much warmer the average water is than the room, and set **emitter_exponent** too, as the rating difference is only used with it. In a 21°C room, 45/40 water averages 42.5°C, which is 21.5°C warmer:

```yaml
  heat_output: 4000
  emitter_rating_delta: 21.5
  emitter_exponent: 1.3
```

Add up all the litres of water, add in some extra for the piping and an expansion vessel if present (e.g. 5-10 litres) and set **heat_volume** accordingly.

Set **heat_min_power** and **heat_max_power** to the minimum and maximum **thermal output** of the boiler or heat pump in watts, not electrical input. Set both for a small heat pump: the minimum is 7000 W by default, and a minimum above the maximum makes Predheat forecast too much energy. For example, a heat pump delivering 7 kW of heat at COP 4 consumes approximately 1.75 kW of electricity.

Set **hysteresis** (default 0.5°C) to the amount below target at which the model turns heating **on**. Set **hysteresis_off** (default 0.1°C) to the amount above target at which heating turns **off**.

Set **heating_cop** to the maximum COP used by the model (existing configurations using **heat_cop** are still supported). For a gas boiler, use 1.0; gas efficiency is adjusted separately. For a heat pump, use an appropriate best-case COP for your installation. Predheat scales this using **heat_pump_efficiency** according to outdoor temperature. The code default is 0.9 when neither key is set, so heat-pump users should set this explicitly.

**heating_cop** can also be a sensor. It must be the best-case COP, not a seasonal average (SCOP), because Predheat lowers it again for colder weather. If the sensor is unavailable or reads 0, as a live COP does while the heat pump is off, Predheat keeps the last value it read, or uses 4.3 if it has not read one since Predbat started.

Set **heat_delivered** to a cumulative kWh sensor of the heat your heat pump puts out, if it has one, and Predheat works out the COP for you. It divides the heat delivered by **heating_energy**, over the same days of history it reads for everything else (8 days by default), and allows for how cold it was. The result is used instead of **heating_cop** once there are 10 kWh of heat to go on; until then, and in summer, **heating_cop** is used. Both sensors must cover the same thing, either both with hot water or both without. The measured COP is published as **predheat.heating_cop**, with today's COP in its **today** attribute and the best-case COP used by the model in **highest_cop**. It covers recent days, so it is not a SCOP; the **Predheat** page shows that separately.

Set **flow_temp** To the target flow temperature of your system, either via a sensor or as a fixed value. E.g. gas boilers are often set to say 60 or 70 degrees while heat pumps are much lower e.g. 30 or 40.

Set **flow_difference_target** to the difference between the target flow temperature and Predheat's modelled heating-water temperature (`volume_temp`) at which the model reaches full heating power. This is **not** the measured flow-minus-return temperature difference. A boiler might use approximately 40°C, while a heat pump generally needs a smaller value.

Set **hot_water_temperature** to a sensor on your hot water cylinder to see it on the **Predheat** page and the Overview **Heat pump** card. It is only shown, as Predheat doesn't model hot water.

Set **volume_temp** If you have a sensor on your radiators which can confirm the water temperature, this must not be near the heat pump/boiler but instead as close to the
interior temperature sensor as possible. If you do not have a sensor then instead PredHeat will calculate the next temperature and store it in **next_volume_temp** for use
in the next calculation cycle. A sensor near the heat pump also reads the hot water runs, so a forecast made during one starts with heating water that is too hot. Set **heating_active** as well, so that those runs are left out of the suggested radiator output.

For energy rates, they will come from the Predbat configuration, ensure you have your electric or gas rates set correctly.

Note you can also change the tables for **gas_efficiency**, **heat_pump_efficiency** and **delta_correction** in the Predheat configuration but the defaults should be fine to get going.
The points you set are mixed in with the built-in ones, which are every 2°C from -20 to 20°C for **heat_pump_efficiency**. Setting only a few leaves the built-in values between them, so the COP can jump up and down as the temperature changes. Either set every one of those points or leave the table out. With **heat_delivered** set, you don't normally need it.

Set **run_every** to how often you want Predheat to update its heat energy prediction. By default this is every 5 minutes.

Now comes the tricky part, we need to calculate the heat loss for your house:

What will help here is historical temperature data, find a time period in the last few weeks when your heating was turned off (for a few hours beforehand) and the house is cooling down.
Measure the number of degrees the house drops by in a given time period. Divide that figure (e.g. 1.5 degrees) by the time period e.g. (3 hours) and then again divide it by the
average difference between the inside and outside temperature
(e.g. 19 degrees inside, 9 degrees outside, so a temperature difference of 10 degrees) = 1.5 degrees / 3 hours / 10 degrees difference = 0.05. Set that figure to **heat_loss_degrees**.
It may be best to compute this when it's cold out and if you have your heating turned off overnight.

_Note in future versions of Predheat I might make this calculation automatic._

Next, estimate **heat_loss_watts**, the house's heat-loss coefficient in
watts per °C of indoor/outdoor temperature difference (W/°C).

A useful starting estimate is to find a period when the indoor temperature is
approximately steady while heating is running. Divide the **thermal power
delivered to the house** by the indoor/outdoor temperature difference, allowing
for other heat gains where possible. For example, 3,000 W of heat maintaining
20°C indoors when it is 10°C outside suggests approximately 300 W/°C,
neglecting other gains.

For heat pumps, electrical consumption is not thermal output: multiply
electrical input by COP, or use a reliable measurement of delivered heat.
If the room temperature is rising or falling, some energy is changing the
building's stored heat, so this simple steady-state estimate is less reliable.
Treat it as an initial calibration and compare predictions against several
heating periods.

Then you can set **heat_gain_static** to be the static heat output of other things in your house eg. computers and people. You can figure this out by looking at how many degrees of
temperature difference your house can maintain without any heating and multiply up your heat loss watts figure by this.

### Scheduled target temperatures (Climate Scheduler)

By default, Predheat estimates future thermostat setpoints from the history of
`target_temperature`. If you use the third-party [Climate Scheduler](https://github.com/kneave/climate-scheduler)
integration to control your thermostat, you can optionally use its future
setpoint changes in the Predheat forecast instead:

```yaml
predheat:
  target_temperature: sensor.my_heating_setpoint
  target_temperature_schedule: climate.my_thermostat
```

Keep `target_temperature` pointing to the **current effective setpoint** (including
any manual override). Set `target_temperature_schedule` to the climate entity
managed by Climate Scheduler. Replace both example entity IDs with yours. The
schedule is fetched when Predheat updates its forecast; the current effective
setpoint applies until the next scheduled temperature change.

If Climate Scheduler is unavailable, its schedule is disabled or invalid, or a
required Workday lookup fails, Predheat falls back to its existing historical
setpoint prediction.

Predheat also forecasts explicit `hvac_mode: off` and `hvac_mode: heat` changes.
An `off` interval prevents the simulated heat source from running, while the
house and radiator water continue cooling normally. A node with `noChange: true`
(or `temp: null`) can change HVAC mode without changing the temperature setpoint.
The current HVAC state of the scheduled climate entity is also used for
schedules containing only temperature changes. If it is `off`, heating remains
disabled throughout the forecast unless a future `heat` node switches it back on.
Only `heat` and `off` are modelled. An unknown current HVAC mode preserves the
existing heating assumption for temperature-only schedules, but causes a fallback
to historical setpoint prediction when explicit HVAC-mode changes are scheduled.

### Weather Compensation

If your heat source makes use of weather compensation then add the following to the configuration to map out your heat curve. The example has a flow temp of 45C at -3C outside and 25C at 15C outside:

```yaml
  weather_compensation:
    -3: 45.0
    15: 25.0
```

Predheat will fill in the gaps between the points provided.

When it is colder than the lowest point or warmer than the highest, Predheat uses the flow temperature at that end of the curve.

#### Curves that move with the setpoint

Some controllers move the whole heating curve when their room setpoint changes, so a night setback lowers the flow temperature.
To model this, set **weather_compensation_setpoint** to the setpoint your curve was read at, and point **target_temperature** (or **target_temperature_schedule**) at the controller's setpoint.
Predheat then moves the curve by the difference, along the 45° line: `flow = curve(outdoor - difference) + difference`.

```yaml
  weather_compensation_setpoint: 20
```

#### Heating run by weather compensation only

By default Predheat models a room thermostat. If your heat pump has none, and runs whenever it is cold enough outside, set:

```yaml
  heating_control: weather_compensation
  heating_limit: 16
```

- The heating runs while the forecast outdoor temperature is below **heating_limit** (default 16°C, often called the summer limit), at the flow temperature from your curve. The room settles where the heating balances the heat loss.
- You don't need **target_temperature**. Without it, Predheat publishes no target temperature.
- If you set **target_temperature** but not **weather_compensation_setpoint**, it is treated as a room thermostat that can only stop the heating: off at **hysteresis_off** above the target, and allowed again at **hysteresis** below it.
- An `off` period in Climate Scheduler still stops the heating.
- The forecast doesn't use **heating_active** or **smart_thermostat**. **Work out from my data** still uses **heating_active**, to leave out hot water.

Predictions depend on your calibration, and some conditions are less certain:

- This mode has not been checked against measurements below about 5°C outside.
- Working out heat loss and COP from an electricity meter alone is the least accurate way. A heat meter, or temperature probes on the pipes, helps a lot.
- Predheat doesn't model hot water, so a meter that includes it gives worse results.

### Underfloor heating

Underfloor heating works with water only a few degrees warmer than the room, where the built-in radiator table is too coarse. Set **emitter_exponent** to use a formula instead:

`output = heat_output x (water to room difference / emitter_rating_delta) ^ emitter_exponent`

```yaml
  # 6 kW from the floor with water 10 degrees warmer than the room
  heat_output: 6000
  emitter_rating_delta: 10
  emitter_exponent: 1.1
```

An exponent of about 1.1 suits underfloor heating and 1.3 suits radiators. **emitter_rating_delta** is the difference your **heat_output** figure is quoted at, 50 by default.
When **emitter_exponent** is set, **delta_correction** is not used.

### Link Predheat to Predbat

Add a **load_forecast** entry in `apps.yaml` to configure Predbat to use the [Predheat load forecast](apps-yaml-forecasts.md#load-forecast):

```yaml
  load_forecast:
    - predheat.heat_energy$external
```

### Exclude Heat Pump load

If your **load_today** sensor in `apps.yaml` already contains your heat pump load then when Predbat forecasts your house load, the heat pump load will be double counted - once from historical house load data, and once from the Predheat forecast.

To resolve this you need to use **load_exclude_energy** to [exclude heat pump load](apps-yaml.md#excluding-other-loads) from the historical house load energy. e.g.:

```yaml
  load_exclude_energy:
    heat_pump: sensor.ashp_energy_today
```
