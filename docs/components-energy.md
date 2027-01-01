# Energy supplier and data components

The components that connect Predbat to energy suppliers, demand-response services and other data feeds. For what components are and how to manage them, see [Predbat Components](components.md).

## Octopus Energy Direct (octopus)

**Can be restarted:** Yes

### What it does (octopus)

Connects to your Octopus Energy account to automatically download your tariff rates, including support for dynamic tariffs like Agile and Intelligent Octopus. This ensures Predbat always has the most accurate and up-to-date energy pricing.

### When to enable (octopus)

- You're an Octopus Energy customer
- You want automatic tariff updates
- You're on a variable tariff (Agile, Intelligent Octopus, etc.)
- You want to see your actual consumption data

### Important notes (octopus)

- Works with all Octopus tariffs including Agile and Intelligent Octopus
- Automatically manages Intelligent Octopus smart charging slots
- Updates rates automatically, no manual intervention needed
- With `octopus_automatic` on (the default), the component sets `metric_octopus_import` and `metric_standing_charge` in Predbat, and also `metric_octopus_export` and `metric_octopus_gas` when it finds an export or gas tariff on your account. If an export or gas agreement later ends, it clears that setting again, so the plan stops using the old rates. It replaces any `apps.yaml` lines for those settings (such as the Octopus Energy integration's `re:` patterns from a template), so you can delete them. The exception is a direction where you have set your own `metric_spot_*`, `metric_energidataservice_*` or `metric_stromligning_*` source: your source is kept and the `metric_octopus_*` line for that direction is left alone, so delete it yourself, because it out-ranks your source. See [Which rate source is used](energy-rates.md#which-rate-source-is-used). Remove any `rates_import_octopus_url` / `rates_export_octopus_url` lines too, as they take precedence. With `octopus_automatic` off, set them yourself

### Configuration Options (octopus)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `key` | String | Yes | - | `octopus_api_key` | Your Octopus Energy API key |
| `account_id` | String | Yes | - | `octopus_api_account` | Your Octopus Energy account number (starts with A-) |
| `automatic` | Boolean | No | true | `octopus_automatic` | Set to `true` to automatically configure Predbat to use this Component (no need to update `apps.yaml`) |

### How to get your API credentials (octopus)

1. Log in to your Octopus Energy account at <https://octopus.energy>
2. Go to your account dashboard
3. Find your API key (usually in Developer settings)
4. Your account number is shown on your dashboard (format: A-XXXXXXXX)

---

## Kraken Energy (kraken)

**Can be restarted:** Yes

### What it does (kraken)

Connects to the Kraken GraphQL API used by **EDF** and **E.ON Next** to automatically discover your electricity tariff and download import (and optionally export) rates. Once the tariff is discovered, rates are fetched from the provider's public REST API and wired directly into Predbat — no manual rate configuration needed.

On first run the component queries your account for active meter point agreements, identifies the correct tariff code and product code, then polls for fresh rates every 10 minutes and re-checks the tariff every 30 minutes so any mid-contract tariff changes are picked up automatically.

### When to enable (kraken)

- You are an EDF or E.ON Next customer in the UK
- You want Predbat to automatically track your tariff rates (including time-of-use and half-hourly tariffs)
- You want export rates fetched automatically if you have a solar/battery export arrangement

### Important notes (kraken)

- **EDF and E.ON Next only** — this component uses the Kraken GraphQL schema specific to those providers and will not work with Octopus Energy (use the `octopus` component instead)
- The component automatically sets `metric_octopus_import` and `metric_standing_charge` in Predbat, and will also set `metric_octopus_export` **when an export tariff is discovered** — no manual `apps.yaml` edits are needed for those settings once the relevant tariffs have been detected and the component is running.<BR>
If you have set your own rate source in `apps.yaml`, your entry is kept in preference to the Kraken rates for that direction, but the standing charge is still set. See [Which rate source is used](energy-rates.md#which-rate-source-is-used).
- E.ON Next customers who have solar export may have their import and export on **separate account numbers** — in this case the component will attempt to discover the export account automatically via an address-matching strategy, or you can provide `export_account_id` explicitly
- For OSS (self-hosted) installations you need to supply credentials — either an API key (`api_key` auth method) or email/password (`email` auth method). SaaS/cloud-managed installations use OAuth and have credentials managed automatically. If you can't find a way to generate a separate API key for your provider, use the `email` auth method with the same email/password you use to sign into your normal EDF or E.ON Next online account — no separate key is required for that method
- **E.ON Next customers currently need an API key.** E.ON Next stopped accepting email/password sign-in for the Kraken API in October 2026 (see [#5580](https://github.com/springfall2008/batpred/issues/5580)) and its website does not offer an API key. Generate one with the [Kraken API key generator](web-interface.md#kraken-api-key) in the Predbat web interface (**Advanced → Kraken API Key**), then set `kraken_auth_method: api_key` and `kraken_key`
- If the login is rejected, `sensor.predbat_kraken_<account>_account_status` turns to `error`, `binary_sensor.predbat_components_healthy` turns off and `predbat.status` reports the Kraken component error with the reason. Cached rates and dispatches carry on being published meanwhile; the `dispatches_fetched_at` attribute on the `intelligent_dispatch` sensor shows how old the dispatches are. Fix the credentials, then restart Predbat or the Kraken component
- For accounts with a SmartFlex-managed EV device, an `intelligent_dispatch` binary sensor is published per device (see [Published entities](#published-entities-kraken)) and automatically wired into `octopus_intelligent_slot`, exactly like Octopus Intelligent Go — no manual `apps.yaml` configuration is needed for this. Make sure **switch.predbat_octopus_intelligent_charging** (see [car charging docs](car-charging.md)) is turned On so Predbat actually uses the dispatch slots for planning

### Configuration Options (kraken)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `provider` | String | Yes | - | `kraken_provider` | Energy provider: `edf` or `eon` |
| `account_id` | String | Yes | - | `kraken_account_id` | Your account number (shown on your bill or online account dashboard) |
| `auth_method` | String | No | `oauth` | `kraken_auth_method` | Authentication method: `oauth` (SaaS/managed), `api_key`, or `email` |
| `key` | String | No | - | `kraken_key` | API key — required when `auth_method` is `api_key` |
| `email` | String | No | - | `kraken_email` | Account email — required when `auth_method` is `email` |
| `password` | String | No | - | `kraken_password` | Account password — required when `auth_method` is `email` |
| `mpan` | String | No | Auto | `kraken_mpan` | Preferred import MPAN — only needed if you have multiple meter points and the wrong one is selected |
| `export_account_id` | String | No | Auto | `kraken_export_account_id` | Export account number — only needed for E.ON Next customers where import and export are on separate accounts and auto-discovery fails |
| `export_mpan` | String | No | Auto | `kraken_export_mpan` | Preferred export MPAN — only needed if auto-discovery selects the wrong export meter point |
| `base_url` | String | No | Auto | `kraken_base_url` | Override the API base URL — advanced use only (e.g. proxying GraphQL calls) |

**Security note:** Store credentials in `secrets.yaml`:

```yaml
# secrets.yaml
kraken_key: YOUR_REAL_API_KEY
kraken_password: YOUR_REAL_PASSWORD
```

### apps.yaml configuration example (kraken)

**EDF — API key authentication:**

```yaml
  kraken_provider: edf
  kraken_account_id: A-12345678
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

**E.ON Next — API key authentication (recommended):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

**E.ON Next — email/password authentication (being phased out by E.ON Next):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678
  kraken_auth_method: email
  kraken_email: myemail@example.com
  kraken_password: !secret kraken_password
```

**E.ON Next — with explicit export account (split accounts):**

```yaml
  kraken_provider: eon
  kraken_account_id: A-12345678        # import account
  kraken_export_account_id: A-87654321 # export account (different number)
  kraken_auth_method: api_key
  kraken_key: !secret kraken_key
```

### How to find your account number (kraken)

Your account number is displayed on your bill and in your online account dashboard. It typically starts with `A-` followed by 8 digits.

### Published entities (kraken)

All entities use the pattern `sensor.predbat_kraken_{account_id}_{suffix}` (account number with hyphens replaced by underscores). For example, account `A-12345678` produces:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_kraken_a_12345678_account_status` | Connection status: `discovering`, `connected`, or `error` (login rejected); `requests_total` / `failures_total` attributes count API calls since start |
| `sensor.predbat_kraken_a_12345678_tariff_code` | Active import tariff code (e.g. `E-1R-FLEX-22-11-25-A`) |
| `sensor.predbat_kraken_a_12345678_import_rates` | Import rate periods — consumed by Predbat automatically |
| `sensor.predbat_kraken_a_12345678_import_standing` | Daily standing charge in £/day |
| `sensor.predbat_kraken_a_12345678_export_rates` | Export rate periods — only present when an export tariff is found |
| `binary_sensor.predbat_kraken_a_12345678_intelligent_dispatch[_N]` | On when a SmartFlex dispatch slot is active for device `N` — only present for accounts with a SmartFlex-managed EV device. The `dispatches_fetched_at` attribute is when the dispatches were last fetched successfully |
| `sensor.predbat_kraken_a_12345678_free_electricity` | EDF Flextras free hours you have booked: `on` during a booked hour, `off` otherwise, with the booked hours in the `events` attribute - consumed by Predbat automatically and priced at 0p (see [EDF Flextras](energy-rates.md#kraken-integration-for-edf-or-eonnext)). EDF accounts only |

Predbat is automatically configured to use these energy rates once Kraken is enabled.

The `rates` attribute of the import and export rates sensors holds only the rate periods Predbat can use: those within N + 1 days either side of today's midnight, plus one spare day ahead, where N is `forecast_hours` (at least 24) rounded up to whole days - so at most 3 days back and 4 days ahead with the default 48 hours (fewer when the provider has not returned that many).
Older periods are left out, so a long fixed contract does not grow the attribute past Home Assistant's 16 KB recorder limit. The sensor's state is the number of periods in that attribute.

---

## Axle Energy VPP (axle)

**Can be restarted:** Yes

### What it does (axle)

Connects to Axle Energy's Virtual Power Plant (VPP) [UK] service to receive and track demand response events.
When Axle schedules export events, this component will track them and store the history for up to 9 days.
The component publishes a binary sensor that turns on when an event is currently active.

If configured in Predbat's `apps.yaml` Predbat will control your inverter to export in response to the Axle event and adjusts the export energy rate to account for the extra payment from Axle.

Sign up with my referral code here: <https://vpp.axle.energy/landing/grid?ref=R-VWIICRSA>

*Please note you are not allowed to be on Octoplus at the same time, so contact Octopus if you need to be removed from this scheme.*

Select control my battery for 'Events Only'.

### When to enable (axle)

- You're enrolled in Axle Energy's VPP program and want Predbat to be aware of the scheduled events and plan for them.

### Important notes (axle)

- Polls the Axle API every 10 minutes for updates
- Stores event history for up to 9 days
- Events are added to history as soon as they start (become active)
- Binary sensor (default name `binary_sensor.predbat_axle_event`) is `on` when an event is currently active, `off` otherwise
- Current event details and event history are available as sensor attributes ('event_current' and 'event_history')
- Alert notification sent when Predbat adds a new Axle VPP event to the Predbat plan
- When **axle_control** is enabled (set to `true` in `apps.yaml`), Predbat will enter read-only mode during active VPP events (default is `false`)
    - Read-only mode prevents Predbat from controlling the inverter while VPP events are running
    - Predbat judges whether an event is running from its start and end times in `event_current`, rather than waiting for the binary sensor's state to change. With an API key (BYOK), read-only starts on the plan cycle at the event's start time and ends on the cycle at its end time
    - In managed mode, `event_current` only holds the half-hour price slot that was active at the last price-curve fetch (every 10 minutes). Read-only still ends on the cycle at that slot's end time, but it starts for a new slot only once a fetch has published that slot, which can be up to 10 minutes into it
    - Status will show as "Read-Only (Axle)" when this feature is active

### Configuration Options (axle)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `api_key` | String | Yes, unless in managed mode | - | `axle_api_key` | Your Axle Energy API key from the VPP portal |
| `pence_per_kwh` | Integer | No | 100 | `axle_pence_per_kwh` | Payment rate in pence per kWh for VPP events |
| `automatic` | Bool | No | true | `axle_automatic` | When enabled use the default Axle event entity name (**binary_sensor.predbat_axle_event**) |
| `control` | Bool | No | false | `axle_control` | When enabled puts Predbat into Read-Only mode during Axle events |
| `managed_mode` | Bool | No | false | `axle_managed_mode` | Managed mode, for sites that Axle manages through a partner such as Predbat.com: events are read from the site's price curve using partner credentials instead of your own API key. Self-hosted users with an API key should leave this off |
| `site_id`, `partner_username`, `partner_password` | String | Managed mode only | - | `axle_site_id`, `axle_partner_username`, `axle_partner_password` | The Axle site and partner login used in managed mode. These are supplied by the partner, not something you get from the Axle VPP portal. Sensitive: keep them in `secrets.yaml` |
| `api_base_url` | String | No | `https://api.axle.energy` | `axle_api_base_url` | Address of the Axle API. Leave at the default |

### How to get your API credentials (axle)

1. Log in to your Axle Energy VPP portal at <https://vpp.axle.energy>
2. Navigate to the Home Assistant integration section
3. Copy your API key
4. Paste it into **axle_api_key** in `apps.yaml`

### Sensor Attributes (axle)

The binary sensor `binary_sensor.predbat_axle_event` provides the following attributes:

- `event_current`: List containing the current event (if any), with fields:
    - `start_time`: Event start time (timezone-aware datetime)
    - `end_time`: Event end time (timezone-aware datetime)
    - `import_export`: Event type ("import" or "export")
    - `updated_at`: Last update timestamp
    - `pence_per_kwh`: Payment rate for this event
- `event_history`: List of past events (up to 9 days) with the same fields as above

---

## Carbon Intensity API (carbon)

**Can be restarted:** Yes

### What it does (carbon)

Retrieves current and forecast carbon intensity data for the UK electricity grid. This allows Predbat to make environmentally-conscious decisions, charging your battery when grid electricity is greener and discharging when it's more carbon-intensive.

### When to enable (carbon)

- You want to minimize your carbon footprint
- You're interested in carbon-aware energy management
- You're in the UK (uses UK National Grid data)
- You want to see carbon intensity alongside cost optimisation

### How it works (carbon)

- Uses your postcode to get regional carbon intensity data
- Provides both current intensity and forecasts
- Updates automatically throughout the day, fetching a new forecast every 4 hours and retrying after a failed refresh with a growing gap (15, 30, 60, then every 120 minutes) until one succeeds
- Publishes **sensor.predbat_carbon_intensity**: the state is the current intensity, with `forecast`, `last_updated` and `refresh_error` attributes
- When a refresh fails, Predbat carries on with the forecast it already has, and the sensor's `refresh_error` attribute gives the reason (null after a good refresh); `last_updated` is when the forecast in use was downloaded.
- If the refresh keeps failing for an hour, or the forecast held no longer covers the current time, `binary_sensor.predbat_components_healthy` turns off and `predbat.status` reports the Carbon Intensity API component error with the reason.
- Once every forecast point has passed, the sensor's state is `unknown` and its `forecast` attribute is empty until a download succeeds.
- After a Home Assistant restart, which drops the sensor, Predbat publishes it again within a minute.

Note: To use the carbon data in Predbat you also have to turn on **switch.predbat_carbon_enable**. If you want to optimise your plan for carbon then you also need to adjust the carbon weighting.

### Configuration Options (carbon)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `postcode` | String | Yes | - | `carbon_postcode` | Your UK postcode for regional carbon intensity data |
| `automatic` | Boolean | No | false | `carbon_automatic` | Set to `true` to automatically point Predbat to the carbon data |

---

## Alert Feed (alert_feed)

**Can be restarted:** Yes

### What it does (alert_feed)

Monitors weather alert feeds (MeteoAlarm) for severe weather warnings that might impact your energy usage or solar generation. Predbat can use this information to adjust its planning accordingly.

### When to enable (alert_feed)

- You want Predbat to be aware of weather alerts
- You want to adjust battery strategy based on weather warnings
- You're in an area with frequent severe weather

### How it works (alert_feed)

- Checks for alerts every 30 minutes
- Processes weather warnings for your area
- Can be configured with custom alert URLs and filters in `apps.yaml`

### Configuration Options (alert_feed)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `alert_config` | Dictionary | Yes | {} | `alerts` | Alert configuration including URL and filters |

### Configuration example

See the [Weather Alert](apps-yaml-advanced.md#weather-alert-system) for more details

---

## Temperature API (temperature)

**Can be restarted:** Yes

### What it does (temperature)

Fetches temperature forecasts from the Open-Meteo API to provide accurate temperature predictions for the next 48+ hours.
This temperature data is used by the ML Load Prediction component to improve load forecasting accuracy, especially for homes with electric heating or air conditioning systems.
Without ML Load Prediction it is used to move the load forecast with the temperature in homes heated by electricity, see [electric heating](customisation.md#electric-heating).

### When to enable (temperature)

- You are using ML Load Prediction and want improved accuracy
- Your home is heated by electricity, such as with a heat pump. Setting **select.predbat_heat_pump** to **yes** switches it on for you, unless you set `temperature_enable: false`
- Your energy consumption is significantly affected by temperature (heating/cooling)
- You want temperature forecasts available for other automations

### How it works (temperature)

- Fetches temperature data from Open-Meteo API every hour
- Uses your location coordinates (from `temperature_latitude`/`temperature_longitude` or defaults to `zone.home`)
- Provides current temperature and hourly forecasts
- Publishes data to `sensor.predbat_temperature` with forecasts in the `results` attribute
- Automatically retries on API failures with exponential backoff

**Important**: This component is **recommended** when using ML Load Prediction, as temperature data can improve prediction accuracy for households with electric/heat-pump heating.

### Configuration Options (temperature)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `temperature_enable` | Boolean | No | Follows the heat pump setting | `temperature_enable` | Set to `true` to enable temperature forecasts, or `false` to never fetch them. When not set they are fetched only while **select.predbat_heat_pump** is **yes** |
| `temperature_url` | String | No | Open-Meteo API URL | `temperature_url` | API URL with LATITUDE/LONGITUDE placeholders |
| `temperature_latitude` | Float | No | Uses zone.home | `temperature_latitude` | Latitude for temperature forecast location |
| `temperature_longitude` | Float | No | Uses zone.home | `temperature_longitude` | Longitude for temperature forecast location |

### Configuration example (temperature)

```yaml
predbat:
  # Enable temperature forecasts (recommended for ML load prediction)
  temperature_enable: true

  # Optional: specify location (defaults to zone.home)
  # temperature_latitude: 51.5074
  # temperature_longitude: -0.1278
```

### Accessing temperature data (temperature)

Temperature data is published to:

- `sensor.predbat_temperature` - Current temperature with forecast in `results` attribute

The `results` attribute contains a dictionary of timestamp strings (ISO format with timezone) to temperature values in °C.

---
