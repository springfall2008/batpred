# Heat pump forecast

Predbat can forecast your heat pump's electricity based on the outdoor temperature forecast and add it to the load forecast.
It is for houses where heating makes up a large share of the load, so a cold spell would otherwise be planned for as an average day.

## Table of Contents

- [Why a separate forecast](#why-a-separate-forecast)
- [What you need](#what-you-need)
- [Configuration](#configuration)
- [Trying it in read-only mode](#trying-it-in-read-only-mode)
- [How it works](#how-it-works)
- [Using a local outdoor sensor](#using-a-local-outdoor-sensor)
- [Using it with ML load prediction or days_previous](#using-it-with-ml-load-prediction-or-days_previous)
- [Hot water](#hot-water)
- [The forecast sensor](#the-forecast-sensor)
- [Charting the curve](#charting-the-curve)
- [Troubleshooting](#troubleshooting)

## Why a separate forecast

The load forecast, whether from [ML load prediction](load-ml.md) or from `days_previous`, is built from your recent history.
A heat pump's energy follows the outdoor temperature: a day at 0 °C can use two or three times the energy of a day at 10 °C.
When a cold spell arrives the recent history doesn't contain one, and the forecast comes out short, often by 10 kWh or more over 48 hours.

The heat pump forecast fits a heating curve to your heat pump's own history (energy used each day against the day's mean outdoor temperature) and applies it to the temperature forecast.
Your heat pump meter is taken out of the house load history, so ML load prediction or `days_previous` forecasts the rest of the house, and the heat pump forecast is added on top.

In testing on several houses its 48-hour heat pump forecast was much closer to what was used than `days_previous`, with the biggest gain on cold days, when the load forecast otherwise falls furthest short.

## What you need

- **An energy meter for the heat pump** in Home Assistant: a kWh sensor that counts up (one that resets at midnight is fine), covering the heat pump's electricity.
  A list of sensors is added together, for example one for each heat pump.
- **The temperature component** turned on (`temperature_enable: true`, see [Energy supplier and data components](components-energy.md)).
  It provides the temperature forecast and the location used to look up past temperatures.
- **History** helps but isn't required. On first start the component reads up to a year of your meter's hourly long-term statistics from Home Assistant, and the past temperatures from the Open-Meteo archive.
  Without statistics it builds up history from the last 8 days and carries on from there.

A house without a separate heat pump meter isn't supported yet.

## Configuration

Add these to `apps.yaml`:

```yaml
predbat:
  temperature_enable: true

  heat_pump_forecast_enable: true
  heat_pump_energy: sensor.ashp_energy_today
  # It starts read-only. Once you're happy with its forecast, set this to false to add it to the plan
  heat_pump_forecast_shadow: true
```

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `heat_pump_forecast_enable` | Boolean | false | Turns the heat pump forecast on |
| `heat_pump_energy` | Sensor or list | none | The heat pump's energy meter(s), kWh counting up |
| `heat_pump_outdoor_temperature` | Sensor | none | Optional local outdoor temperature sensor to fit the curve on, see [Using a local outdoor sensor](#using-a-local-outdoor-sensor) |
| `heat_pump_forecast_shadow` | Boolean | true | Read-only mode: publish the forecast and its accuracy, but leave the load and the plan unchanged. Set to false to use the forecast |

If you already list your heat pump under [`load_exclude_energy`](apps-yaml.md#excluding-other-loads) with the name `heat_pump` (or `heatpump`, or `heat_pump_2` and so on for more than one), you can leave out `heat_pump_energy`: those entries are used as the meter.

## Trying it in read-only mode

The heat pump forecast starts in read-only mode (`heat_pump_forecast_shadow` is true unless you set it to false), so using it in your plan is a deliberate step.
In read-only mode the forecast is worked out and published as normal, but your load history and plan stay exactly as they were.
Each day's forecast is kept and compared with what the heat pump actually used, so you can see how well it does on your house before you rely on it. This record is only for you to check: the forecast doesn't need it, and works from your meter's history from the start.

1. Turn on `heat_pump_forecast_enable` and restart Predbat.
2. Leave it for a few days, ideally including some change in the weather.
3. Look at the `forecast_check` attribute of `sensor.predbat_heat_pump_forecast`: each day's forecast against the actual, with the average error in `forecast_check_mae`.
   The log also has a line each morning such as `HeatPumpForecast: 2026-12-20 forecast 31.2 kWh, actual 29.8 kWh (+1.4)`.
4. When you're happy, set `heat_pump_forecast_shadow: false` and restart.

If your heat pump is also listed in `load_exclude_energy`, it stays out of the load history in read-only mode too, as it did before.

## How it works

**The heating curve.** Every 30 minutes the component fits:

> energy per day = a + b × D + c × D²

where D is the number of degrees the day's mean outdoor temperature is below a **balance point**.
The balance point is the daily mean temperature above which the house needs no heating, because sunshine, people and appliances keep it warm. It is typically 12–16 °C, and the component works it out from your data (between 6 and 18 °C).
Above the balance point the forecast is the baseline a, which is mostly hot water; below it the energy rises as it gets colder.
The last 365 days are used, with recent days counting more (weighting halves about every 60 days), so the curve follows changes to your heat pump's settings or your house.
Days from around the same time last year count too: in December the house needs more heat at a given temperature than in April, with less sun and longer nights, so last winter's days help this winter's forecast.

**Mild days.** With the heating on, a heat pump doesn't fade away to nothing as the weather gets milder: it ticks over at its lowest output during your heating hours, and still heats the hot water. The curve can't show that, and would forecast too little.
So on mild days the forecast uses the average of your own days at a similar temperature from the last 120 days, with recent days counting more. It starts to take over from the curve at 7 °C below the balance point, and has fully taken over at 4 °C below.
Only days around the time the heating was running are used. If it hasn't run in the last 4 days, or there are too few similar days, the curve is used. This means `forecast_days_kwh` can be higher or lower than the curve on your chart for a mild day.

**Yesterday's temperature.** A house holds heat, so a mild day after a cold one needs more heating than a mild day after another mild one. The temperature used for each day is 85% that day's and 15% the day before's, both when the curve is fitted and when it is used for the forecast.

**Heating switched off for the season.** While your heating is on, days when it was switched off are left out of the fit. Otherwise an autumn day at 12 °C, when the house was still warm from the summer, would teach the curve that 12 °C needs no heating.
A day counts as switched off if it was cooler than 16 °C and there was no heating within 3 days either side. Heating means more than 1.5 kWh above what the heat pump uses in warm weather.
If there has been no heating in the last 4 days, all days are used, so the forecast stays low until you switch the heating on, and then follows within a day.

**Meter faults and unusual days.** A day with next to no energy while it was cold enough to heat (below 10 °C), or on which the curve expects at least 2 kWh, is taken as a meter that stopped counting, and left out. A heat pump's standby alone normally uses more than that, so genuine quiet days are kept.
The other days of the same outage are left out too, including milder ones and the part-recorded day at each end.
Days far from the curve (more than 3 kWh, four times the typical spread and half the curve's value), such as a catch-up spike when a meter comes back or a day away, are left out of a second fit. They are listed in `curve_outliers`.

**The daily shape.** Each forecast day's energy is spread across the hours the way your heat pump actually used it on days in the last 28 that had a similar temperature.
The component doesn't need to know your thermostat's schedule: it learns it from when your heat pump ran.
If your heating is set back overnight and on mild days the heat pump stays off until the morning, the forecast for a mild day does the same.
If on cold days it ran through the night despite the setback, the forecast for a cold day includes that too.
Timed hot water and anything else that happens at the same time each day are kept in the same way.
After you change your schedule, the shape follows within a few weeks as days with the new schedule build up.

**Colder and milder hours.** Half of each forecast day's energy follows that learned shape, and the other half follows each hour's forecast temperature: the colder the hour, the more of the day's energy goes into it.
A peak that comes at the same time on most days, such as a hot water cycle, stays in its own hour and isn't spread. The forecast is an average of similar days, so if the cycle is sometimes skipped because the cylinder is already hot, the forecast peak is lower than on a day when it runs.
This only applies to the hours your heat pump normally runs, so overnight setbacks are kept.
On a mild afternoon followed by a cold evening, more of the day's energy goes into the evening, when the heat pump will actually need it, so Predbat is less likely to export energy you'll need before the next cheap period.
It doesn't change how much energy is forecast for each day.

**Recent changes.** If the last 7 days used more or less than the curve says, for example after you raised the flow temperature, the forecast is scaled by half the difference (between 0.7 and 1.4) until the curve catches up. This is published as `curve_bias`. It compares what the heat pump actually used on each of the last 7 days with the curve's value for that day's temperature, from the meter's history, so it works from the first run and needs at least 3 usable days among the 7.

**Colder than you've seen.** The curve is followed down to 5 °C below the coldest day in its history, then held flat. A house that has only seen a mild autumn gets a sensible forecast for its first cold snap, and the limit moves down as colder days are recorded.

**Before the curve is ready.** The curve needs at least 14 days of history covering at least 5 °C of temperature, including 5 days cool enough for heating.
Until then, or if there is no temperature forecast, the forecast is the heat pump's average day over the last 7 days.

**During the day.** Each 30-minute run uses the latest temperature forecast for the hours ahead and the recorded temperatures for the hours already past, so a wrongly forecast cold morning corrects itself through the day.

## Using a local outdoor sensor

By default the curve is fitted against the temperature that Predbat's temperature component records, which comes from a weather model for your location.
If your heat pump has its own outdoor sensor available in Home Assistant, the curve can be fitted on that instead, as it measures the air your heat pump actually works in:

```yaml
heat_pump_outdoor_temperature: sensor.ashp_outdoor_temperature
```

The forecast still has to come from the weather forecast, so the component learns how your sensor reads compared with the forecast temperature, from the last 28 days that have both, and adds that offset to the forecast temperatures.
Its history is read from the sensor's long-term statistics, so the sensor needs a `state_class` of `measurement`.
Until 5 days with both are available, the forecast temperature is used on its own.
On a day the sensor missed, the forecast temperature plus the offset is used.

The sensor's attributes show `temperature_source`, the offset (`local_offset`) and how much it varies from day to day (`local_offset_spread`).
A sensor that tracks the outdoor air closely has a small spread, typically well under 0.5 °C.
A sensor on a house wall, in a porch or in the sun can read warm by varying amounts, with a spread of a degree or more, and can make the forecast worse; in that case leave this option out.

In testing, a heat pump's own sensor improved the 48-hour forecast a little overall and more on cold days (from 8.2 to 6.2 kWh on one house), while a wall-mounted sensor made it worse.

## Using it with ML load prediction or days_previous

While the heat pump forecast is on (and not read-only), the heat pump meter is taken out of the load history that both ML load prediction and `days_previous` use.
ML load prediction then learns and forecasts the rest of the house, and its forecast will be lower than before; this is expected, as the heat pump is added back by this forecast.
When you turn read-only mode off (or back on), ML load prediction discards its saved history and model and trains again, because the saved history still includes (or lacks) the heat pump and it would be counted twice. It starts again from the history Home Assistant has, usually about 10 days, so its forecast may be less accurate for a while. The log has a line starting `ML Component: The loads taken out of the history have changed`.
This doesn't happen if the same heat pump sensor was already being taken out through `load_exclude_energy` or `car_charging_energy`.

In the plan, this forecast is part of the **Load kWh** column. It isn't in the debug column **XLoad kWh**, which with ML load prediction shows its forecast for the rest of the house.
With **switch.predbat_plan_debug** on, the plan in the web interface also has a **Heat Pump kWh** column showing this forecast on its own. It is in brackets in read-only mode, as it is then not part of **Load kWh**.

The heat pump forecast is added on top of the plan's load in the same way as [additional house loads](apps-yaml-forecasts.md#additional-house-load-forecast), after `load_scaling` and the in-day adjustment, so the rest of the house running high or low doesn't scale the heat pump's forecast.

Don't use it alongside Predheat's forecast in `load_forecast`, or the heat pump will be counted twice.

## Hot water

If your heating and hot water are metered separately, give only the **heating** meter as `heat_pump_energy`.
Hot water depends far more on how the household uses it (baths or showers, every day or every few days in summer) than on the outdoor temperature, so it is better left in the house load for ML load prediction or `days_previous` to forecast.

If one meter covers both, that's fine: the hot water becomes part of the curve's baseline, and the daily shape keeps its timing.

## The forecast sensor

`sensor.predbat_heat_pump_forecast` has the heat pump's forecast energy for the rest of today as its state, and these attributes:

| Attribute | Description |
| --------- | ----------- |
| `results` | Cumulative forecast from now, in the format the load forecast reads |
| `mode` | `curve`, or `fallback` while the curve is not ready |
| `applied` | false in read-only mode |
| `forecast_days_kwh` | The latest forecast energy for the whole of today and the next two days |
| `forecast_check` | Each recent day's day-ahead forecast against the actual |
| `forecast_check_mae` | The average error of those days, in kWh |
| `curve_base`, `curve_a`, `curve_b`, `curve_c` | The fitted balance point (°C) and curve |
| `curve_days`, `curve_rmse`, `curve_temp_min` | Days used, the fit's typical daily error (kWh) and the coldest day seen |
| `curve_bias` | The recent-change scaling |
| `curve_outliers` | Days left out of the fit as unusual |
| `points` | The last 120 days as [date, temperature, kWh, status, curve kWh]; status is `used`, or one of those left out of the fit: `stuck` (a meter outage), `outlier` or `off` (heating switched off for the season) |
| `curve_points` | The curve as [temperature, kWh], for charting |
| `forecast_hourly` | The forecast for two days ago, yesterday, today and tomorrow, kWh in each hour from midnight. Up to today it is the day-ahead forecast, fixed at midnight; tomorrow's is updated until then |
| `days_in_table` | Days of history kept |
| `temperature_source` | `forecast`, or the local outdoor sensor once its offset is known |
| `local_offset`, `local_offset_spread`, `local_offset_days` | The local sensor's mean offset from the forecast temperature, its day-to-day spread (°C) and the days it is based on |

The sensor's attributes are larger than Home Assistant's recorder stores, so you will see an "exceed maximum size" warning for it. Its history isn't needed: add it to the recorder `exclude` list as shown in the [FAQ](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log).

### What changes during the day

The forecast is remade every 30 minutes with the latest weather forecast, and the plan always uses the newest one.
A copy of each day's forecast is also fixed at midnight, so you can see how good the forecast made the day before was. If that copy kept updating, it would look better than it was.

| Figure | Changes as time passes | Changes with the weather forecast |
| ------ | ---------------------- | --------------------------------- |
| The sensor's state (rest of today) and `results` | Yes | Yes |
| The heat pump forecast in the plan (unless read-only) | Yes | Yes |
| `forecast_days_kwh` (whole days) | No | Yes |
| `forecast_hourly` for tomorrow | No | Yes, until midnight |
| `forecast_hourly` for today and earlier days | No | No, fixed at midnight |
| `forecast_check` | No | No, it uses the forecast fixed at midnight |
| **Forecast so far** on the chart below | Yes | No, it adds up today's fixed forecast to the current time |

The energy your heat pump has used so far today does not change today's forecast. In testing on five homes, scaling the evening by how the day was going made the forecast worse in four of them and no better in the fifth.
Today's use counts from tomorrow, when the curve is fitted with today as a complete day.

## Charting the curve

With the [Plotly graph card](https://github.com/dbuezas/lovelace-plotly-graph-card) you can plot each day against the fitted curve.
It shows what the component has learned, and the days it left out (a meter that stopped counting, or a day far from the curve) are drawn in light grey:

```yaml
type: custom:plotly-graph
title: Heat pump energy against temperature
hours_to_show: 1
layout:
  height: 450
  margin:
    t: 40
    l: 50
    r: 20
    b: 50
  xaxis:
    type: linear
    autorange: false
    range: [-8, 22]
    title:
      text: Daily mean temperature (°C)
  yaxis:
    autorange: true
    title:
      text: kWh per day
entities:
  - entity: sensor.predbat_heat_pump_forecast
    name: Days used
    mode: markers
    marker:
      size: 6
    extend_to_present: false
    filters:
      - fn: |-
          ({hass}) => { const p = hass.states["sensor.predbat_heat_pump_forecast"].attributes.points.filter(r => r[3] === "used"); return { xs: p.map(r => r[1]), ys: p.map(r => r[2]) }; }
  - entity: sensor.predbat_heat_pump_forecast
    name: Days left out
    mode: markers
    marker:
      size: 6
      color: lightgrey
    extend_to_present: false
    filters:
      - fn: |-
          ({hass}) => { const p = hass.states["sensor.predbat_heat_pump_forecast"].attributes.points.filter(r => r[3] !== "used"); return { xs: p.map(r => r[1]), ys: p.map(r => r[2]) }; }
  - entity: sensor.predbat_heat_pump_forecast
    name: Curve
    mode: lines
    line:
      shape: linear
      width: 2
    extend_to_present: false
    filters:
      - fn: |-
          ({hass}) => { const c = hass.states["sensor.predbat_heat_pump_forecast"].attributes.curve_points; return { xs: c.map(r => r[0]), ys: c.map(r => r[1]) }; }
```

The card editor reports that it can't show this card in the visual editor; edit it in the code editor.

## Charting the forecast against what was used

With the [ApexCharts card](https://github.com/RomRider/apexcharts-card) you can compare yesterday's and today's day-ahead forecast, hour by hour, with what the heat pump used, and the outdoor temperature on a second axis.
The forecast line and **Forecast so far** are fixed at midnight, as explained in [What changes during the day](#what-changes-during-the-day).
To show two days ago to tomorrow instead, change `graph_span` to `4d` and `offset` to `-2d`. Tomorrow's part of the line can still change until midnight.
The header shows today's energy so far, used against forecast, up to now.
Used today is added up from Home Assistant's 5-minute statistics rather than read from the sensor, so like the hourly bars it is unaffected by the recorder purging the sensor's history.
The catch is that it can be up to 5 minutes behind the sensor's own reading, which is around 0.1 kWh while the heat pump is running hard.
Each figure takes the colour of its series: orange for what was used, blue for the forecast, and grey for the outdoor temperature (dashed where it is forecast).
Replace `sensor.ashp_energy_today` with your `heat_pump_energy` sensor:

```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Heat pump forecast against actual
  show_states: true
graph_span: 2d
span:
  start: day
  offset: -1d
now:
  show: true
  label: Now
apex_config:
  xaxis:
    labels:
      datetimeUTC: false
      format: ddd HH:mm
  tooltip:
    x:
      format: ddd HH:mm
yaxis:
  - id: energy
    min: 0
    decimals: 1
    apex_config:
      title:
        text: kWh per hour
  - id: temperature
    opposite: true
    decimals: 0
    apex_config:
      title:
        text: Outdoor temperature (°C)
series:
  - entity: sensor.ashp_energy_today
    name: Actual
    type: column
    color: "#e67e22"
    yaxis_id: energy
    statistics:
      type: change
      period: hour
      align: middle
    show:
      in_header: false
  - entity: sensor.predbat_heat_pump_forecast
    name: Day-ahead forecast
    type: line
    curve: stepline
    color: "#2e86de"
    yaxis_id: energy
    show:
      in_header: false
    data_generator: |
      const out = [];
      const days = entity.attributes.forecast_hourly || {};
      for (const day of Object.keys(days)) {
        const start = new Date(day + "T00:00:00").getTime();
        days[day].forEach((value, hour) => out.push([start + hour * 3600000, value]));
      }
      return out;
  - entity: sensor.ashp_energy_today
    name: Used today
    color: "#e67e22"
    float_precision: 1
    unit: "\u00a0kWh"
    yaxis_id: energy
    statistics:
      type: change
      period: 5minute
    group_by:
      func: sum
      duration: 1d
    transform: "return x === 0 ? 1e-6 : x;"
    show:
      in_chart: false
  - entity: sensor.predbat_heat_pump_forecast
    name: Forecast so far
    color: "#2e86de"
    float_precision: 1
    unit: "\u00a0kWh"
    yaxis_id: energy
    show:
      in_chart: false
    data_generator: |
      const d = new Date();
      const key = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      const hours = (entity.attributes.forecast_hourly || {})[key] || [];
      const done = hours.slice(0, d.getHours()).reduce((a, b) => a + b, 0);
      const part = (hours[d.getHours()] || 0) * d.getMinutes() / 60;
      return [[Date.now(), done + part || 1e-6]];
  - entity: sensor.predbat_temperature
    name: Temperature
    type: line
    color: "#7f8c8d"
    yaxis_id: temperature
    extend_to: false
    show:
      in_header: false
    data_generator: |
      const now = Date.now();
      return Object.entries(entity.attributes.results || {}).map(([t, v]) => [new Date(t).getTime(), v]).filter(p => p[0] <= now);
  - entity: sensor.predbat_temperature
    name: Temperature forecast
    type: line
    stroke_dash: 4
    color: "#7f8c8d"
    yaxis_id: temperature
    extend_to: false
    show:
      in_header: false
      in_legend: false
    data_generator: |
      const now = Date.now();
      return Object.entries(entity.attributes.results || {}).map(([t, v]) => [new Date(t).getTime(), v]).filter(p => p[0] >= now);
```

If you widen the chart to include tomorrow, you can also show tomorrow's total in the header. Add this series after **Forecast so far**.
It is grey to set it apart from today's figures, and can change every 30 minutes until midnight:

```yaml
  - entity: sensor.predbat_heat_pump_forecast
    name: Forecast tomorrow
    color: gray
    float_precision: 1
    unit: "\u00a0kWh"
    yaxis_id: energy
    show:
      in_chart: false
    data_generator: |
      const d = new Date();
      d.setDate(d.getDate() + 1);
      const key = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
      const hours = (entity.attributes.forecast_hourly || {})[key] || [];
      return [[Date.now(), hours.reduce((a, b) => a + b, 0) || 1e-6]];
```

## Troubleshooting

- **`mode` stays `fallback`.** The curve needs 14 days covering a 5 °C spread with some heating days. In mild weather this can take a few weeks without long-term statistics.
- **The log says there are no long-term statistics.** The meter needs a `state_class` of `total` or `total_increasing` for Home Assistant to keep statistics. History then builds up from the last 8 days.
- **The forecast is well out after a change.** After a big change (a new flow temperature, weather compensation on or off) the 7-day correction covers part of it within a week, and the curve catches up over the following weeks. The curve can only learn the change at temperatures it has seen since, so one made in mild weather reaches the cold end once there have been some cold days.
- **The forecast seems low on a much colder day than any before.** Below 5 °C colder than the coldest day seen, the forecast is held flat until colder days are recorded.
