# apps.yaml: forecasts and rates

The `apps.yaml` settings for solar and load forecasts, energy rates and tariff comparison. The general rules for editing `apps.yaml` are on [apps.yaml settings](apps-yaml.md).

## Solar Forecast

As described in the [Predbat installation instructions](install.md#solar-forecast-install), Predbat needs a solar forecast
in order to predict solar generation and battery charging.

The Solar forecast configuration in `apps.yaml` should be configured for either for the [Solcast integration](#solcast-solar-forecast), [Forecast.solar](#forecastsolar-solar-forecast) or [Open-Meteo](#open-meteo-solar-forecast).

When Predbat downloads the forecast directly (Solcast API, Forecast.solar or Open-Meteo) and a refresh fails, it carries on planning with the last forecast it cached.
If the refresh keeps failing, then within about an hour `binary_sensor.predbat_components_healthy` turns off and `predbat.status` reports the Solar API component error with the reason,
e.g. `Open-Meteo forecast not refreshed since Sun 08:12, using cached data`, where the time is when the cached forecast in use was downloaded. Serving a cached forecast that is not yet due for a refresh is normal and does not count as a failure.
A cached forecast is kept for 7 days after its last successful download. Once it is gone the reason reads e.g. `Open-Meteo forecast download failing with no cached copy to use` instead, and there is no solar forecast for the plan until a download succeeds.

### Solcast Solar Forecast

As described in the [Predbat installation instructions](install.md#solar-forecast-install), Predbat needs a solar forecast
in order to predict solar generation and battery charging which can be provided by the Solcast integration.

By default, the template `apps.yaml` is pre-configured to use the [Solcast forecast integration](install.md#solcast-home-assistant-integration-method) for Home Assistant.
The `apps.yaml` contains regular expressions for the following configuration items that should auto-discover the Solcast forecast entity names:

```yaml
  pv_forecast_today: re:(sensor.(solcast_|)(pv_forecast_|)forecast_today)
  pv_forecast_tomorrow: re:(sensor.(solcast_|)(pv_forecast_|)forecast_tomorrow)
  pv_forecast_d3: re:(sensor.(solcast_|)(pv_forecast_|)forecast_(day_3|d3))
  pv_forecast_d4: re:(sensor.(solcast_|)(pv_forecast_|)forecast_(day_4|d4))
```

They are unlikely to need changing although a few people have reported their entity names don't contain 'solcast' so worth checking, or editing if you have non-standard names:

- **pv_forecast_today** - Entity name for today's Solcast forecast
- **pv_forecast_tomorrow** - Entity name for tomorrow's Solcast's forecast
- **pv_forecast_d3** - Entity name for Solcast's forecast for the day after tomorrow
- **pv_forecast_d4** - Entity name for Solcast's forecast for two days after tomorrow

Sensors for d5, d6 & d7 are supported by Predbat, but not that useful so are not pre-defined in the template.

If you do not have a PV array then comment out or delete these Solcast lines from `apps.yaml`.

Alternatively, Predbat can obtain the [solar forecast directly from Solcast](install.md#predbat-direct-solcast-method) and the Solcast integration is thus not required.
Uncomment the following Solcast cloud interface settings in `apps.yaml` and set the API key correctly:

```yaml
  solcast_host: 'https://api.solcast.com.au/'
  solcast_api_key: !secret solcast_api_key
  solcast_poll_hours: 8
```

Keep `solcast_api_key` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Note that by default the Solcast API will be used to download all sites (up to 2 for hobby accounts), if you want to override this set your sites manually using
**solcast_sites** as an array of site IDs:

```yaml
  solcast_sites:
    - 'xxxx'
```

If you have more than 2 array orientations and thus more than one Solcast API key, enter each key in a list:

```yaml
  solcast_api_key:
    - xxxx_API_key_1
    - yyyy_API_key_2
```

Keep in mind hobbyist accounts only have 10 polls per day so you need to ensure that the solcast_poll_hours refresh period is set so that you do not exceed the 10 poll limit.
If you have two arrays then each Solcast refresh will consume 2 polls so its suggested that you set solcast_poll_hours to 4.8 to maximise your polls over a 24 hour period (5 polls a day, 24/5=poll every 4.8 hours).
If you use the same Solcast account for other automations the total polls need to be kept under the limit or you will experience failures.

If you use the same Solcast account for other automations the poll frequency will need to be reduced to ensure the total polls is kept under your account daily poll limit or you will experience failures.

If Solcast refuses a download with a 429 (rate limit) error, Predbat carries on using the last forecast it downloaded and tries again after about 30 minutes, then 1 hour, then every 2 hours, until a download succeeds.
If Solcast's reply asks for a longer wait then Predbat waits for that long instead (up to 24 hours).
Restarting Predbat clears the wait.

If you have multiple PV arrays connected to hybrid inverters or you have AC-coupled inverters, then ensure your PV configuration in Solcast covers all arrays.

If however, you have a mixed PV array setup with some PV that does not feed into the inverters that Predbat is managing
(e.g. hybrid GE inverters with older firmware but a separate older FIT array that directly feeds AC into the house),
then it's recommended that Solcast is only configured for the PV connected to the inverters that Predbat is managing.<BR>
NB: Gen2, Gen3 and Gen1 hybrid inverters with the 'fast performance' firmware can charge their batteries from excess AC that would be exported, so for these inverters, you should configure Solcast with your total solar generation capability.

Solcast produces 3 forecasted PV estimates, the 'central' (50% or most likely to occur) PV forecast, the '10%' (1 in 10 more cloud coverage 'worst case') PV forecast, and the '90%' (1 in 10 less cloud coverage 'best case') PV forecast.<BR>
By default, Predbat will use the central (PV50) estimate and apply to it the **input_number.predbat_pv_metric10_weight** weighting of the 10% (worst case) estimate.
You can thus adjust the metric10_weight to be more pessimistic about the solar forecast.<BR>
The 90% (best case) estimate is also used by default, controlled by **switch.predbat_calculate_pv90_plan** (On by default, and hidden behind
**switch.predbat_performance_tweaks**). Its weighting is **input_number.predbat_pv_metric90_weight** (expert mode, defaulting to 0.15). Weighting the 90%
estimate makes Predbat price in a chance of a better-than-forecast day, which makes it somewhat less willing to charge from the grid. Simulating the extra
scenario costs planning time, so if your machine is struggling you can turn On **switch.predbat_performance_tweaks** to reveal the switch and turn it Off -
while it is Off no PV90 scenario is simulated at all.
See [Solar PV adjustment options](customisation.md#solar-pv-adjustment-options).

Predbat models cloud coverage by modulating each PV scenario toward the next forecast percentile above it - PV10 toward PV50, PV50 toward PV90 - up and down
on a 5-minute interval while holding the total over each half hour. This can have an impact on planning, especially for things like freeze charging which could
assume the PV will cover the house load but it might not due to clouds, and for systems whose array is large enough to clip against the inverter or export limit.

### **pv_array_kwp**

The total DC array size in kWp, used to cap how far the PV90 scenario's modulation may extrapolate above the forecast:

```yaml
  pv_array_kwp: 18.54
```

This is detected automatically from the `kwp` figures in your **forecast_solar** or **open_meteo_forecast** configuration, so you only need to set it when using
Solcast or the Solcast HA integration, neither of which publishes an array size. Leaving it unset with such a source simply leaves the cap inactive.

Set the DC array size, not your inverter rating - on a DC-oversized system these differ, and it is precisely that oversizing which causes clipping.

See also [PV configuration options in Home Assistant](customisation.md#solar-pv-adjustment-options).

### Forecast.solar Solar Forecast

The Forecast.solar service can also be used in Predbat, the free version offer access without an API Key but is limited to hourly data and does not provide any 10% or 90% data.
Predbat Solar calibration can use past data to improve this information and provide both the 10% and the 90% data, each derived from the central forecast
and capped so neither can exceed what your array can physically produce.

You can create one or more rooftops by providing a list of the data for each one, they will be summed up automatically.

The latitude and longitude are your location in world, or for the UK you can set a postcode.

The azimuth is the direction of the roof: 0=North, -90=East, 90=West, -180/180 = South
The declination is the angle of the panels, e.g. 45 for a sloped roof or 20 for those on a flat roof
The efficiency relates to the aging of your panels, 0.95 is for newer systems but they will lose around 1% each year.
The optional forecast_solar_max_age setting sets the number of hours between updates to PV data, the default is 8.
The optional `azimuth_zero_south` (default False) can be set to True if you prefer to supply the azimuth already in the Forecast.solar convention (0=South, -90=East, 90=West, ±180=North) rather than the default Predbat convention (0=North). When True, Predbat passes the value straight to the API without conversion.

```yaml
  forecast_solar:
    - postcode: SW1A 2AB
      kwp: 3
      azimuth: 45
      declination: 45
      efficiency: 0.95
  forecast_solar_max_age: 4
```

or you can set longitude and latitude if you are not in the UK or postcode does not work:

```yaml
      latitude: 51.5072
      longitude: -0.1276
```

Optionally you can set an api_key for personal or professional accounts and you can also set 'days' to define how many future days of data the forecast includes (2 for free, 3 for personal or 6 for professional)

``` yaml
  forecast_solar:
    - postcode: SW1A 2AB
      api_key: !secret forecast_solar_api_key
      days: 3
```

Note you can omit any of these settings for a default value. They do not have to be exact if you use Predbat auto calibration for PV to improve the data quality.

### Open-Meteo backup for Forecast.solar

If you set `forecast_solar_open_meteo_backup: true`, Predbat will automatically fall back to the [Open-Meteo](#open-meteo-solar-forecast) API whenever Forecast.solar returns no data (for example, due to a server error, rate limiting, or an outage).

When the fallback is active, Predbat derives the Open-Meteo request from the same `forecast_solar` configuration entries (latitude, longitude, postcode, declination, azimuth, kwp, efficiency), so no extra configuration is needed. If you also have an `open_meteo_forecast` section configured, that configuration is used for the backup request instead, which lets you apply Open-Meteo-specific options such as `shading_factors`.

```yaml
  forecast_solar:
    - postcode: SW1A 2AB
      kwp: 3
      azimuth: 45
      declination: 45
      efficiency: 0.95
  forecast_solar_open_meteo_backup: true
```

### Using Open-Meteo as the primary source

Setting `forecast_solar_open_meteo_first: true` reverses the order: Predbat fetches from Open-Meteo
first and only calls Forecast.solar if Open-Meteo returns no data. Your existing `forecast_solar`
per-array entries (latitude, longitude, postcode, declination, azimuth, kwp, efficiency) are reused
as-is. If you also have an `open_meteo_forecast` section, that is used instead, which lets you apply
Open-Meteo-specific options such as `shading_factors`.

```yaml
  forecast_solar:
    - postcode: SW1A 2AB
      kwp: 3
      azimuth: 45
      declination: 45
  forecast_solar_open_meteo_first: true
```

While Open-Meteo is succeeding, Forecast.solar is not called at all, so no Forecast.solar API quota
is consumed.

Note that `forecast_solar_max_age` is not reused while this flag is set — it only applies to the
Forecast.solar path. The refresh interval instead comes from `open_meteo_forecast_max_age`
(default 4 hours).

If `forecast_solar_open_meteo_backup` is also set to true, it has no effect: `forecast_solar_open_meteo_first`
already makes Open-Meteo the primary source, so there is nothing left for the backup setting to do.

Note that PV calibration compares the last seven days of recorded forecasts against actual
generation. After changing the source, that history still holds values from the previous source, so
the calibration scaling factor takes up to seven days to settle. Predbat logs a warning when the
source changes. Do not judge the accuracy of the new source until the settling period has passed.

## Open-Meteo Solar Forecast

[Open-Meteo](https://open-meteo.com/) is a free, open-source weather API that provides solar irradiance forecasts with no API key required.
Predbat fetches the Global Tilted Irradiance (GTI) for each array and converts it to a power estimate using a PVWatts cell-temperature model.
Ensemble members are used to derive the PV10 pessimistic and PV90 optimistic estimates alongside the central PV50.
For each hour Predbat takes the ensemble's 10th and 90th percentiles as a ratio of the ensemble's own median, and applies those ratios to the PV50,
so the gap either side of PV50 is wider when the weather models disagree and narrower when they agree.
When PV calibration is on, PV10 and PV90 are scaled by the same calibration as the PV50.
If the ensemble data cannot be downloaded, PV10 and PV90 are created from the worst and best of your recent days instead.

You can define one or more rooftop arrays by providing a list; they will be summed automatically.

The azimuth uses the same convention as all other Predbat solar configs (Solcast/Forecast.solar): 0=North, -90=East, 90=West, -180/180=South. Predbat converts this to the Open-Meteo convention (0=South) internally.
The optional `azimuth_zero_south` (default False) can be set to True if you prefer to supply the azimuth already in the Open-Meteo convention (0=South, -90=East, 90=West, ±180=North). When True, Predbat passes the value straight to the API without conversion.
The declination is the angle of the panels from horizontal (e.g. 35 for a typical pitched UK roof).
For the UK you can use a postcode instead of latitude/longitude.
The optional `efficiency` (default 1.0) is the panel efficiency as a fraction where 1.0 = 100% (no losses), e.g. 0.95 for 5% losses from wiring and soiling. This uses the same convention as Forecast.solar.
The optional `open_meteo_forecast_max_age` sets the number of hours between refreshing the cached API data (default 4.0 hours).
The optional `models` (per array) picks which [Open-Meteo weather models](https://open-meteo.com/en/docs) are used, as a list or a comma-separated string.
When it is not set, Open-Meteo chooses its `best_match` model for your location. If you list several models, Predbat requests them all and uses their hour-by-hour average;
a model with no value for an hour (each model has its own forecast horizon) is left out of that hour's average.

Things to know when listing models:

- Models have different horizons (for example the HARMONIE-based KNMI/DMI models reach about 2.5 days and the UKMO UK 2 km model less, while IFS reaches 15 days). Beyond the shortest horizon the average is taken over fewer models, so the smoothing from averaging fades with lead time rather than degrading gracefully. Treat day 3 and later as less averaged than day 1.
- `models` only changes the central (P50) estimate. The P10/P90 band still comes from the separate `icon_seamless` ensemble request and does not follow this list.
- Open-Meteo returns temperature and wind speed per model as well, and Predbat averages those the same way, so the panel temperature derating still sees the models' temperature and wind.
- Each distinct `models` list is a separate request and cache entry, so changing the list triggers a fresh download.

```yaml
  open_meteo_forecast:
    - postcode: SW1A 2AB
      kwp: 3.5
      declination: 35
      azimuth: 180
      efficiency: 0.95
  open_meteo_forecast_max_age: 4.0
```

or with latitude/longitude if you are outside the UK:

```yaml
  open_meteo_forecast:
    - latitude: 51.5072
      longitude: -0.1276
      kwp: 3.5
      declination: 35
      azimuth: 180
```

For a house with two differently oriented roof aspects, add a second entry to the list:

```yaml
  open_meteo_forecast:
    - postcode: BS1 4DJ
      kwp: 1.56
      declination: 23
      azimuth: -133
    - postcode: BS1 4DJ
      kwp: 2.73
      declination: 45
      azimuth: 45
```

To average several weather models:

```yaml
  open_meteo_forecast:
    - postcode: SW1A 2AB
      kwp: 3.5
      declination: 35
      azimuth: 180
      models: ecmwf_ifs025,ecmwf_aifs025_single,icon_seamless,ukmo_seamless,gfs_seamless
```

Note you can omit any of these settings for a default value. They do not have to be exact if you use Predbat auto calibration for PV to improve the data quality.

## Energy Rates

There are a number of configuration items in `apps.yaml` for telling Predbat what your import and export rates are.

These are described in detail in [Energy Rates](energy-rates.md) and are listed here just for completeness. Which of these is used when several are set is described in [Which rate source is used](energy-rates.md#which-rate-source-is-used):

- **plan_interval_minutes** - Sets time duration of the slots used by Predbat for planning
- **metric_octopus_import** - Import rates from the Octopus Energy integration (also enables Agile future rate prediction).
- **metric_octopus_export** - Export rates from the Octopus Energy integration (also enables Agile future rate prediction).
- **metric_spot_import** - Import rates from any other supplier, a sensor with `raw_today` / `raw_tomorrow` attributes (see [Other Energy Spot Rate sensor integrations](energy-rates.md#other-energy-spot-rate-sensor-integrations))
- **metric_spot_export** - Export rates from any other supplier, same format as metric_spot_import
- **metric_octopus_gas** - Gas rates from the Octopus Energy integration
- **octopus_intelligent_slot** - Octopus Intelligent GO slot sensor from the Octopus Energy integration
- **octopus_saving_session** - Energy saving sessions event sensor from the Octopus Energy integration
- **octopus_saving_session_octopoints_per_penny** - Sets the Octopoints per pence
- **rates_import_octopus_url** - Octopus pricing URL (over-rides metric_octopus_import)
- **rates_export_octopus_url** - Octopus export pricing URL (over-rides metric_octopus_export)
- **metric_standing_charge** - Standing charge in major currency unit (pounds, euros, etc)
- **rates_import** - Import rates over a 24-hour period with start and end times
- **rates_export** - Export rates over a 24-hour period with start and end times
- **rates_gas** - Gas rates over a 24-hour period with start and end times
- **rates_import_override** - Over-ride import rate for specific date and time range, e.g. Octopus Power-up events
- **rates_export_override** - Over-ride export rate for specific date and time range
- **futurerate_url** - URL of future energy market prices for Agile users
- **futurerate_adjust_import** and **futurerate_adjust_export** - Whether tomorrow's predicted import or export prices should be adjusted based on market prices or not
- **futurerate_adjust_auto** - Auto-detect which of the import/export rates are Agile and calibrate only those rates; overrides `futurerate_adjust_import` / `futurerate_adjust_export`; requires the Octopus Energy integration or Predbat's Octopus Component
- **futurerate_agilepredict** - Use the AgilePredict Agile price forecast for future minutes with no published or Nord Pool rate; optional **futurerate_agilepredict_region** (A-P, default from the Octopus tariff code) and **futurerate_agilepredict_url**. See [Energy rates](energy-rates.md#agilepredict-forecast)
- **futurerate_peak_start** and **futurerate_peak_end** - start/end times for peak-rate adjustment
- **carbon_postcode** - Postcode to retrieve Carbon intensity grid information for
- **carbon_automatic** - Retrieve Carbon intensity information automatically based upon postcode
- **carbon_intensity** - Carbon intensity of the grid in half-hour slots from an integration.
- **octopus_api_key** - Sets API key to communicate directly with octopus. *Recommended: store in `secrets.yaml` and use `!secret octopus_api_key`*
- **octopus_api_account** - Sets Octopus account number
- **axle_api_key** - API key to communicate with Axle Energy VPP (Virtual Power Plant) service. *Recommended: store in `secrets.yaml` and use `!secret axle_api_key`*
- **axle_pence_per_kwh** - Payment rate in pence per kWh for Axle Energy VPP events (default: 100)
- **axle_automatic** - Optional, whether to use the default entity name **binary_sensor.predbat_axle_event** for axle event details (default `true`, use the default entity name)
- **axle_session** - Optional, enables manual override of the Axle event entity name
- **axle_control** - Optional, whether to switch Predbat to read-only mode during active Axle VPP events (default: false)
- **kraken_provider** - Defines whether you are an EDF or Eon.Next customer
- **kraken_account_id** - Kraken account id (EDF or Eon.Next customers only)
- **kraken_export_account_id** - Separate export account id (if required) for Kraken
- **kraken_auth_method** - How Predbat should authenticate to Kraken
- **kraken_key** - API key to authenticate to Kraken
- **kraken_email** - Email address to authenticate to Kraken
- **kraken_password** - Password to be used with email address to authenticate to Kraken

Note that gas rates are only required if you have a gas boiler, and an iBoost, and are [using Predbat to determine whether it's cheaper to heat your hot water with the iBoost or via gas](customisation.md#iboost-energy-rate-filtering)

## Energy Comparison

You can configure in `apps.yaml` a **compare_list** section to define a list of Energy tariffs for Predbat to compare based on your predicted load and solar generation.

See the [Predbat Compare feature](compare.md) for details of how to define the tariffs to be compared.

## Load Forecast

In addition to the historical house load data that Predbat uses by default, you can optionally provide a forecast of future load
such as is produced by [Predheat for Hot water and Heat Pump heating systems](https://github.com/springfall2008/predheat) or via [Predai](https://github.com/springfall2008/predai)

- **load_forecast** - this should be configured to point to a sensor and attribute. The attribute must be in either
    - The format of 'last_updated' timestamp and 'energy' in incrementing kWh.
    - The format of a dictionary of timestamps and energy data in incremental KWh.

For example:<BR>
![IMAGE](images/load_forecast.png)

Or

![image](https://github.com/springfall2008/batpred/assets/48591903/5ac60be6-7a96-4caf-b53c-f097674e347f)

`apps.yaml` should be configured to point to the forecast sensor and attribute (in the above formats) like this:

```yaml
  load_forecast:
    - sensor_name$attribute_name
```

So if using Predheat it would be configured as:

```yaml
  load_forecast:
    - predheat.heat_energy$external
```

Set **load_forecast_only** to `true` if you do not wish to use the Predbat forecast but instead want to use this as your only forecast data e.g using PredAi:

```yaml
  load_forecast_only: true
  load_forecast:
    - sensor.givtcp_{geserial}_load_energy_today_kwh_prediction$results
```

## Additional House Load Forecast

In addition to the normal historical or ML load forecast, Predbat can add named future load deltas to the forward plan. This is intended for known loads that may not be represented well by history, such as a dishwasher, cooking, hot water, or heating demand.

Each item in **house_load_additional_forecast** is labelled by **name** and can be updated later from a Home Assistant automation using **select.predbat_load_forecast_delta_api**.

The **energy**, **slot_energy**, **duration**, **start_time**, **end_time**, **enabled**, and **weighting** fields are resolved using the standard Predbat argument resolution, so as well as literal values they may reference a Home Assistant entity (for example `energy: sensor.dishwasher_last_cycle_kwh`).

For appliances where you know the total cycle energy, use **energy** in kWh. Predbat will divide the total across the generated plan slots:

```yaml
  house_load_additional_forecast:
    - name: dishwasher
      start_time: "20:00"
      duration: 2.0
      energy: 1.2
```

With a 15-minute plan interval this adds 0.15kWh to each of the eight slots from 20:00 to 22:00, for a total of 1.2kWh.

For advanced cases, use **slot_energy** when you want to set the kWh for each Predbat plan slot directly:

```yaml
  house_load_additional_forecast:
    - name: heating
      start_time: "20:00"
      duration: 2.0
      slot_energy: 0.5
```

The **slot_energy** value is kWh per Predbat plan slot, not the total energy for the full duration. With the default 30-minute plan interval, the example above adds 0.5kWh to each of the four slots from 20:00 to 22:00, for a total of 2.0kWh. With a 15-minute plan interval it would add 0.5kWh to each of eight slots, for a total of 4.0kWh.

Set **enabled** to `false` to leave a named load configured but disabled by default. Predbat will still publish the binary sensor, but it will not add any load to the plan until the API sends `enabled=true`.

```yaml
  house_load_additional_forecast:
    - name: dishwasher_eco
      enabled: false
      start_time: "20:00"
      duration: 2.0
      energy: 1.2
```

Set **duration** to `0` to disable an entry completely.

You can optionally set **end_time** instead of **duration**:

```yaml
  house_load_additional_forecast:
    - name: cooking
      start_time: "18:00"
      end_time: "19:30"
      energy: 1.2
```

If both are set, **end_time** sets the window and **duration** is ignored. A `load_forecast_delta_api` command that sends only one of them replaces the other one from `apps.yaml`.

You can optionally set **weighting** to change the load profile across the duration. A `*` means normal weight `1.0`; if fewer weights are supplied than slots, the final weight is repeated. With **energy**, weighting redistributes the total energy without changing the total. With **slot_energy**, weighting multiplies the per-slot energy. The weights can be written as a string, as below, or as a YAML list such as `[2, 2, "*"]`.

```yaml
  house_load_additional_forecast:
    - name: heating
      start_time: "20:00"
      duration: 2.0
      slot_energy: 0.5
      weighting: "2,2,*"
```

With a 30-minute plan interval this adds 1.0kWh, 1.0kWh, 0.5kWh, and 0.5kWh over the four slots.

Using total **energy** with weighting:

```yaml
  house_load_additional_forecast:
    - name: dishwasher
      start_time: "20:00"
      duration: 2.0
      energy: 1.2
      weighting: "2,2,*"
```

With a 30-minute plan interval this redistributes 1.2kWh as 0.4kWh, 0.4kWh, 0.2kWh, and 0.2kWh.

Fixed YAML entries need a **start_time** and repeat every day, so a load is added on each day the plan covers. A fixed API request may omit it to use the plan slot at which the request is received.

Set **mode** to `flexible` when the load can run at any time before a deadline. For a repeating YAML load with an **end_time**, **start_time** is the earliest allowed start and **end_time** bounds each daily suggested run, which must finish by that time. A one-shot API request uses the same bounds for its first and only suggestion, as described below. If **start_time** is omitted in `apps.yaml`, Predbat uses the current plan slot when a new window is selected. If **end_time** is omitted, Predbat treats the remaining forecast horizon as one window rather than creating daily occurrences.

Predbat scores flexible candidates with the same prediction metric as the optimiser, not just the import rate. The suggested time therefore considers the nominal, PV10 and PV90 solar scenarios, battery state, import/export rates and losses, car-slot cancellation, and other predicted load.

Each candidate start time needs a prediction pass. A flexible load without an **end_time** is searched across the whole forecast horizon, which can be expensive on low-powered hardware. Set **house_load_additional_flexible_max_hours** to cap how far ahead it may be searched and placed. It defaults to the forecast horizon; an earlier explicit **end_time** takes precedence.

```yaml
  house_load_additional_flexible_max_hours: 24
```

```yaml
  house_load_additional_forecast:
    - name: dishwasher_eco
      enabled: false
      mode: flexible
      start_time: "22:00"
      end_time: "07:00"
      duration: 2.0
      energy: 1.2
```

If this is enabled at 16:00, the example may start from 22:00 and must finish by 07:00. If **start_time** is omitted, it may start from now. The **duration** must fit between **start_time** and **end_time**, otherwise the load stays off with a warning. If only **start_time** is given, that is the earliest allowed start today and the load is selected once within the remaining forecast horizon.

While Predbat is running, a selected YAML window is retained across forecast refreshes, including fast updates that do not recompute the plan. A full replan may move it before its suggested start; once that start is reached, the selected duration, energy and weighting stay fixed for the remaining run. After the run finishes, a daily window occurrence remains served until its **end_time**, so it cannot be selected or triggered again inside the same window; the next daily occurrence then becomes eligible. An API request of the same name that runs inside the window also uses it up. Without an **end_time**, the complete forecast-horizon window remains served and another selection becomes eligible only after that horizon closes. This YAML selection state is runtime-only: restarting Predbat clears it, so an appliance-start automation should also check that the appliance is still ready before acting. Changing the YAML profile before its suggested start clears the selection; changing it after the run starts applies to the next occurrence. Disabling or removing the profile clears its saved selection.

Predbat publishes each named load as a binary sensor, for example **binary_sensor.predbat_load_forecast_delta_dishwasher**. Its **target_times** attribute shows the generated slots and **total_energy** their sum; fixed repeating loads include every day covered by the plan. Other attributes are **enabled**, **mode**, **energy**, **slot_energy**, **duration**, **weighting**, **load_mode**, **plan_interval_minutes**, **slots**, **source**, **auto_expire**, **expires_at**, **requested_start**, **requested_end**, **suggested_start**, **suggested_end**, **selection_reason**, **candidate_count**, **selected_metric**, **baseline_metric**, and **selection_locked**.

Forecasts created through **select.predbat_load_forecast_delta_api** are one-shot dynamic loads. Predbat publishes a delete button for these forecasts, for example **button.predbat_load_forecast_delta_dishwasher_delete**. A fixed request is removed at the end of its fixed window. For a flexible request, reaching **suggested_start** locks and consumes the request: Predbat assumes the automation started the appliance and removes the request at that selected run's end, even when the original deadline is later. If the appliance fails to start, delete and resend the request. Automatic retry requires explicit appliance-start confirmation so a successful run is not modelled or triggered twice. YAML entries are static and do not get delete buttons; remove or edit them in `apps.yaml` instead.

To update a named load from a Home Assistant automation, call **select.select_option** on **select.predbat_load_forecast_delta_api**:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?start_time=20:00&duration=2.0&energy=1.2"
```

For a flexible request, include `mode=flexible` and its deadline. A request whose **duration** does not fit between its **start_time** and **end_time** is refused, with a warning in the log:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?enabled=true&mode=flexible&end_time=07:00&duration=2.0&energy=1.2"
```

For one-shot API forecasts, an omitted **start_time** is frozen when the request is received. Sending the same command again changes nothing. Sending a flexible request with other values before its run starts keeps that request time, but works out the deadline and suggested start again; once the run has started, its start stays fixed. Delete the forecast first to create a fresh window.

## PV calibration

When **switch.predbat_metric_pv_calibration_enable** is On (the default) Predbat calibrates your solar forecast from your own generation history - see [PV calibration](customisation.md) for how it works. These optional settings tune it; the defaults suit most systems:

- **pv_calibration_history_days** - how many days of evidence are kept, and how many days the first scan reads (default 28). Home Assistant's recorder keeps 10 days unless you change `purge_keep_days`, so the evidence builds up to this over the following weeks. A long first read bypasses Predbat's history cache. Calibration needs at least 3 days.
- **pv_calibration_scan_days** - how many days each daily scan reads (default 2), more if it has not scanned for longer. A scan whose history read fails is tried again an hour later.
- **pv_calibration_half_life** - how quickly older evidence counts for less, in days (default 3.5): a day's weight halves every this many days. Shorter follows a change in your system faster; longer is steadier.
- **pv_calibration_shrink** - how readily the day factor moves away from 1 (default 0.20). Smaller leaves a forecast that is already accurate for your site more alone; larger follows a real, consistent difference faster.
- **pv_calibration_shrink_slot** - the same for the half-hour shape (default 0.20).

```yaml
  pv_calibration_history_days: 28
  pv_calibration_scan_days: 2
  pv_calibration_half_life: 3.5
  pv_calibration_shrink: 0.20
  pv_calibration_shrink_slot: 0.20
```
