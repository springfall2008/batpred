# Predbat Components

This document provides a comprehensive overview of all Predbat components, their purposes, and configuration options.

## Table of Contents

- [Overview](#overview)
- [Component List](#component-list)
    - [Database Manager (db)](#database-manager-db)
    - [Home Assistant Interface (ha)](#home-assistant-interface-ha)
    - [Home Assistant History (ha_history)](#home-assistant-history-ha_history)
    - [Web Interface (web)](#web-interface-web)
    - [MCP Server (mcp)](components-ai.md#mcp-server-mcp)
    - [AI Chat Agent (chat)](components-ai.md#ai-chat-agent-chat)
    - [GivEnergy Cloud Direct (gecloud)](components-inverters.md#givenergy-cloud-direct-gecloud)
    - [GivEnergy Cloud Data (gecloud_data)](components-inverters.md#givenergy-cloud-data-gecloud_data)
    - [Octopus Energy Direct (octopus)](components-energy.md#octopus-energy-direct-octopus)
    - [Axle Energy VPP (axle)](components-energy.md#axle-energy-vpp-axle)
    - [Ohme Charger (ohme)](components-chargers.md#ohme-charger-ohme)
    - [myenergi (myenergi)](components-chargers.md#myenergi-myenergi)
    - [Wallbox Charger (wallbox)](components-chargers.md#wallbox-charger-wallbox)
    - [Hypervolt Charger (hypervolt)](components-chargers.md#hypervolt-charger-hypervolt)
    - [Fox ESS API (fox)](components-inverters.md#fox-ess-api-fox)
    - [Tesla Powerwall Teslemetry API (teslemetry)](components-inverters.md#tesla-powerwall-teslemetry-api-teslemetry)
    - [Enphase API (enphase)](components-inverters.md#enphase-api-enphase)
    - [Solax Cloud API (Solax)](components-inverters.md#solax-cloud-api-solax)
    - [Solis Cloud API (Solis)](components-inverters.md#solis-cloud-api-solis)
    - [Sigenergy Cloud API (Sigenergy)](components-inverters.md#sigenergy-cloud-api-sigenergy)
    - [DEYE Cloud API (deye)](components-inverters.md#deye-cloud-api-deye)
    - [Sunsynk Cloud API (sunsynk)](components-inverters.md#sunsynk-cloud-api-sunsynk)
    - [AlphaESS Cloud API (alphaess)](components-inverters.md#alphaess-cloud-api-alphaess)
    - [Growatt OpenAPI (growatt)](components-inverters.md#growatt-openapi-growatt)
    - [Predbat Gateway (gateway)](components-inverters.md#predbat-gateway-gateway)
    - [Alert Feed (alert_feed)](components-energy.md#alert-feed-alert_feed)
    - [Carbon Intensity API (carbon)](components-energy.md#carbon-intensity-api-carbon)
    - [Temperature API (temperature)](components-energy.md#temperature-api-temperature)
    - [Kraken Energy (kraken)](components-energy.md#kraken-energy-kraken)
    - [ML Load Prediction (load_ml)](#ml-load-prediction-load_ml)
- [Managing Components](#managing-components)
    - [Checking Component Status](#checking-component-status)
    - [Restarting Components](#restarting-components)
    - [Editing Component Configuration](#editing-component-configuration)
    - [Component Health](#component-health)

## Overview

Predbat uses a modular component architecture where each component provides specific functionality such as database management, cloud API integration, web interfaces, and energy provider integrations.
Each component can be enabled or disabled independently through your `apps.yaml` configuration file.

## Component List

### Database Manager (db)

**Can be restarted:** No

#### What it does (db)

Stores and manages all historical data for Predbat, including energy usage, sensor values, and system states. This allows Predbat to keep its own database of historical information independent of Home Assistant.

#### When to enable (db)

- You want to retain data longer than Home Assistant keeps or you want to run Predbat without Home Assistant.  Under normal use you should not need to configure DB manager and the component will be disabled.

#### Configuration Options (db)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `db_enable` | Boolean | Yes | - | `db_enable` | Set to `true` to enable the database, `false` to disable |
| `db_days` | Integer | No | 30 | `db_days` | Number of days of historical data to keep in the database |
| `db_days_daily` | Integer | No | 365 | `db_days_daily` | Number of days to keep daily-summary rows, which are exempt from `db_days`. Pruned during nightly maintenance |

Nightly maintenance runs at 03:00 local time and deletes the rows that have passed `db_days` or `db_days_daily`. **When upgrading from a version without `db_days_daily`, the first run deletes daily-summary rows older than 365 days**, which earlier versions kept forever, so set `db_days_daily` higher before you upgrade if you want to keep them.

Deleting rows doesn't shrink the database file straight away. The file is rewritten to give the space back to the filesystem only once at least 256 MB can be reclaimed. History reads wait while that runs and may time out, so a warning is logged before it starts.

---

### Home Assistant Interface (ha)

**Can be restarted:** No

#### What it does (ha)

Provides the connection between Predbat and Home Assistant. This is the core communication channel that allows Predbat to read sensor data, control devices, and update its status in Home Assistant.

If you are using Predbat without Home Assistant then this interface layer just talks directly to the Database Manager.

#### When to enable (ha)

This component is always enabled and required for Predbat to function.

#### Configuration Options (ha)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `ha_url` | String | No | `http://supervisor/core` | `ha_url` | Home Assistant API URL (the default is for when using an HA app) |
| `ha_key` | String | No | Auto-detected | `ha_key` | Home Assistant access token (auto-detected when running as app) |
| `db_enable` | Boolean | No | false | `db_enable` | Enable database integration |
| `db_mirror_ha` | Boolean | No | false | `db_mirror_ha` | Copy Home Assistant data into Predbat's database |
| `db_primary` | Boolean | No | false | `db_primary` | Use Predbat's database instead of Home Assistant for the primary data source |

With `db_mirror_ha` or `db_primary`, the database records only the entities Predbat reads or writes, not every entity in Home Assistant. Under `db_primary` all history comes from the database, so an entity Predbat doesn't otherwise use - one you open on the web interface's entity page, say - is recorded only once it has been read, from its next state change. Opening its chart starts that, but the list of entities read isn't kept across a restart, so after one it is recorded again only once it is read again.

---

### Home Assistant History (ha_history)

**Can be restarted:** No

#### What it does (ha_history)

Retrieves and processes historical sensor data from Home Assistant's database (or from the Predbat database).
This component handles all lookups of past energy usage, battery levels, and other historical information.

#### When to enable (ha_history)

This component is always enabled.

#### Configuration Options (ha_history)

No configuration required. This component automatically uses your Home Assistant connection.

---

### Web Interface (web)

**Can be restarted:** Yes

#### What it does (web)

Provides a built-in web server that lets you view and manage Predbat through your web browser. Access dashboards, view battery plans, check logs, and edit configuration all from an easy-to-use web interface.

#### Configuration Options (web)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `enable` | Boolean | No | true | `web_enable` | Set to `false` to turn the web interface off entirely, see [web interface](apps-yaml.md#web-interface) |
| `port` | Integer | No | 5052 | `web_port` | Port number for the web server |
| `username` | String | No | None | `web_username` | Login for the settings pages, see [web interface](apps-yaml.md#web-interface) |
| `password` | String | No | None | `web_password` | Password for the settings pages (keep it in `secrets.yaml`) |

#### How to access (web)

If you use Predbat as a Home Assistant app then click 'Open Web UI' from the app or add Predbat Web UI to your side bar.
If you run Predbat outside then you can access it from the port as configured:  `http://homename:5052`

---

### AI components

<a id="mcp-server-mcp"></a>
<a id="what-it-does-mcp"></a>
<a id="when-to-enable-mcp"></a>
<a id="security-note-mcp"></a>
<a id="configuration-options-mcp"></a>
<a id="how-to-configure-your-mcp-client-mcp"></a>
<a id="oauth-based-mcp-clients-mcp"></a>
<a id="available-commands-mcp"></a>
<a id="asking-an-ai-assistant-to-review-your-setup-mcp"></a>
<a id="keeping-the-response-small-enough-to-be-useful"></a>
<a id="reading-home-assistant-state-mcp"></a>
<a id="ai-chat-agent-chat"></a>
<a id="what-it-does-chat"></a>
<a id="when-to-enable-chat"></a>
<a id="security-note-chat"></a>
<a id="configuration-options-chat"></a>
<a id="available-tools-chat"></a>
<a id="changing-appsyaml-from-chat-chat"></a>

These sections have moved to their own page, [AI components](components-ai.md):

- [MCP Server (mcp)](components-ai.md#mcp-server-mcp)
- [AI Chat Agent (chat)](components-ai.md#ai-chat-agent-chat)

### Inverter cloud components

<a id="givenergy-cloud-direct-gecloud"></a>
<a id="what-it-does-gecloud"></a>
<a id="when-to-enable-gecloud"></a>
<a id="important-notes-gecloud"></a>
<a id="configuration-options-gecloud"></a>
<a id="ems-house-load-gecloud"></a>
<a id="givenergy-api-allowance-gecloud"></a>
<a id="register-reads-gecloud"></a>
<a id="site-export-limits-gecloud"></a>
<a id="ev-chargers-gecloud"></a>
<a id="monitoring-and-control-gecloud"></a>
<a id="charger-control-gecloud"></a>
<a id="how-to-get-your-api-key-gecloud"></a>
<a id="givenergy-cloud-data-gecloud_data"></a>
<a id="what-it-does-gecloud_data"></a>
<a id="when-to-enable-gecloud_data"></a>
<a id="important-notes-gecloud_data"></a>
<a id="configuration-options-gecloud_data"></a>
<a id="solax-cloud-api-solax"></a>
<a id="what-it-does-solax"></a>
<a id="when-to-enable-solax"></a>
<a id="important-notes-solax"></a>
<a id="configuration-options-solax"></a>
<a id="how-to-get-your-api-credentials-solax"></a>
<a id="published-entities-solax"></a>
<a id="testing-your-configuration-solax"></a>
<a id="fox-ess-api-fox"></a>
<a id="what-it-does-fox"></a>
<a id="when-to-enable-fox"></a>
<a id="important-notes-fox"></a>
<a id="configuration-options-fox"></a>
<a id="polling-interval-fox"></a>
<a id="tesla-powerwall-teslemetry-api-teslemetry"></a>
<a id="what-it-does-teslemetry"></a>
<a id="when-to-enable-teslemetry"></a>
<a id="important-notes-teslemetry"></a>
<a id="configuration-options-teslemetry"></a>
<a id="enphase-api-enphase"></a>
<a id="what-it-does-enphase"></a>
<a id="when-to-enable-enphase"></a>
<a id="important-notes-enphase"></a>
<a id="configuration-options-enphase"></a>
<a id="published-entities-enphase"></a>
<a id="solis-cloud-api-solis"></a>
<a id="what-it-does-solis"></a>
<a id="when-to-enable-solis"></a>
<a id="important-notes-solis"></a>
<a id="configuration-options-solis"></a>
<a id="sigenergy-cloud-api-sigenergy"></a>
<a id="what-it-does-sigenergy"></a>
<a id="when-to-enable-sigenergy"></a>
<a id="important-notes-sigenergy"></a>
<a id="configuration-options-sigenergy"></a>
<a id="configuration-example-sigenergy"></a>
<a id="deye-cloud-api-deye"></a>
<a id="what-it-does-deye"></a>
<a id="when-to-enable-deye"></a>
<a id="important-notes-deye"></a>
<a id="configuration-options-deye"></a>
<a id="sunsynk-cloud-api-sunsynk"></a>
<a id="what-it-does-sunsynk"></a>
<a id="when-to-enable-sunsynk"></a>
<a id="important-notes-sunsynk"></a>
<a id="configuration-options-sunsynk"></a>
<a id="alphaess-cloud-api-alphaess"></a>
<a id="what-it-does-alphaess"></a>
<a id="when-to-enable-alphaess"></a>
<a id="important-notes-alphaess"></a>
<a id="configuration-options-alphaess"></a>
<a id="growatt-openapi-growatt"></a>
<a id="what-it-does-growatt"></a>
<a id="when-to-enable-growatt"></a>
<a id="important-notes-growatt"></a>
<a id="configuration-options-growatt"></a>

These sections have moved to their own page, [Inverter cloud components](components-inverters.md):

- [GivEnergy Cloud Direct (gecloud)](components-inverters.md#givenergy-cloud-direct-gecloud)
- [GivEnergy Cloud Data (gecloud_data)](components-inverters.md#givenergy-cloud-data-gecloud_data)
- [SolaX Cloud API (solax)](components-inverters.md#solax-cloud-api-solax)
- [Fox ESS API (fox)](components-inverters.md#fox-ess-api-fox)
- [Tesla Powerwall Teslemetry API (teslemetry)](components-inverters.md#tesla-powerwall-teslemetry-api-teslemetry)
- [Enphase API (enphase)](components-inverters.md#enphase-api-enphase)
- [Solis Cloud API (solis)](components-inverters.md#solis-cloud-api-solis)
- [Sigenergy Cloud API (sigenergy)](components-inverters.md#sigenergy-cloud-api-sigenergy)
- [DEYE Cloud API (deye)](components-inverters.md#deye-cloud-api-deye)
- [Sunsynk Cloud API (sunsynk)](components-inverters.md#sunsynk-cloud-api-sunsynk)
- [AlphaESS Cloud API (alphaess)](components-inverters.md#alphaess-cloud-api-alphaess)
- [Growatt OpenAPI (growatt)](components-inverters.md#growatt-openapi-growatt)

### Energy supplier and data components

<a id="octopus-energy-direct-octopus"></a>
<a id="what-it-does-octopus"></a>
<a id="when-to-enable-octopus"></a>
<a id="important-notes-octopus"></a>
<a id="configuration-options-octopus"></a>
<a id="how-to-get-your-api-credentials-octopus"></a>
<a id="kraken-energy-kraken"></a>
<a id="what-it-does-kraken"></a>
<a id="when-to-enable-kraken"></a>
<a id="important-notes-kraken"></a>
<a id="configuration-options-kraken"></a>
<a id="appsyaml-configuration-example-kraken"></a>
<a id="how-to-find-your-account-number-kraken"></a>
<a id="published-entities-kraken"></a>
<a id="axle-energy-vpp-axle"></a>
<a id="what-it-does-axle"></a>
<a id="when-to-enable-axle"></a>
<a id="important-notes-axle"></a>
<a id="configuration-options-axle"></a>
<a id="how-to-get-your-api-credentials-axle"></a>
<a id="sensor-attributes-axle"></a>
<a id="carbon-intensity-api-carbon"></a>
<a id="what-it-does-carbon"></a>
<a id="when-to-enable-carbon"></a>
<a id="how-it-works-carbon"></a>
<a id="configuration-options-carbon"></a>
<a id="alert-feed-alert_feed"></a>
<a id="what-it-does-alert_feed"></a>
<a id="when-to-enable-alert_feed"></a>
<a id="how-it-works-alert_feed"></a>
<a id="configuration-options-alert_feed"></a>
<a id="configuration-example"></a>
<a id="temperature-api-temperature"></a>
<a id="what-it-does-temperature"></a>
<a id="when-to-enable-temperature"></a>
<a id="how-it-works-temperature"></a>
<a id="configuration-options-temperature"></a>
<a id="configuration-example-temperature"></a>
<a id="accessing-temperature-data-temperature"></a>

These sections have moved to their own page, [Energy supplier and data components](components-energy.md):

- [Octopus Energy Direct (octopus)](components-energy.md#octopus-energy-direct-octopus)
- [Kraken Energy (kraken)](components-energy.md#kraken-energy-kraken)
- [Axle Energy VPP (axle)](components-energy.md#axle-energy-vpp-axle)
- [Carbon Intensity API (carbon)](components-energy.md#carbon-intensity-api-carbon)
- [Alert Feed (alert_feed)](components-energy.md#alert-feed-alert_feed)
- [Temperature API (temperature)](components-energy.md#temperature-api-temperature)

### EV charger components

<a id="ohme-charger-ohme"></a>
<a id="what-it-does-ohme"></a>
<a id="when-to-enable-ohme"></a>
<a id="important-notes-ohme"></a>
<a id="holding-a-charger-off-for-an-export-ohme"></a>
<a id="configuration-options-ohme"></a>
<a id="myenergi-myenergi"></a>
<a id="what-it-does-myenergi"></a>
<a id="when-to-enable-myenergi"></a>
<a id="important-notes-myenergi"></a>
<a id="configuration-options-myenergi"></a>
<a id="how-to-get-your-api-key-myenergi"></a>
<a id="published-entities-myenergi"></a>
<a id="controls-myenergi"></a>
<a id="zappi-charge-control-myenergi"></a>
<a id="the-control-switch"></a>
<a id="when-predbat-hands-the-zappi-back"></a>
<a id="two-things-to-expect"></a>
<a id="holding-a-charger-off-for-an-export-myenergi"></a>
<a id="known-limitation-myenergi"></a>
<a id="testing-your-configuration-myenergi"></a>
<a id="wallbox-charger-wallbox"></a>
<a id="setting-it-up-wallbox"></a>
<a id="trying-it-from-the-command-line-wallbox"></a>
<a id="what-it-publishes-wallbox"></a>
<a id="automatic-configuration-wallbox"></a>
<a id="predbat-led-charging-wallbox"></a>
<a id="holding-a-charger-off-for-an-export-wallbox"></a>
<a id="configuration-options-wallbox"></a>
<a id="hypervolt-charger-hypervolt"></a>
<a id="setting-it-up-hypervolt"></a>
<a id="trying-it-from-the-command-line-hypervolt"></a>
<a id="what-it-publishes-hypervolt"></a>
<a id="automatic-configuration-hypervolt"></a>
<a id="predbat-led-charging-hypervolt"></a>
<a id="holding-a-charger-off-for-an-export-hypervolt"></a>
<a id="configuration-options-hypervolt"></a>

These sections have moved to their own page, [EV charger components](components-chargers.md):

- [Ohme Charger (ohme)](components-chargers.md#ohme-charger-ohme)
- [myenergi (myenergi)](components-chargers.md#myenergi-myenergi)
- [Wallbox Charger (wallbox)](components-chargers.md#wallbox-charger-wallbox)
- [Hypervolt Charger (hypervolt)](components-chargers.md#hypervolt-charger-hypervolt)

### ML Load Prediction (load_ml)

**Can be restarted:** Yes

#### What it does (load_ml)

Uses a neural network to predict your household energy consumption for the next 48 hours based on historical patterns, time-of-day, day-of-week, and optionally temperature and PV generation data.
This provides more accurate load predictions than simple averaging, especially for households with variable usage patterns.

#### When to enable (load_ml)

- You want more accurate load predictions than historical averages
- Your energy consumption has regular daily/weekly patterns
- You have at least 1 day of historical load data (7+ days recommended)
- You want Predbat to automatically adapt to changing consumption patterns

#### How it works (load_ml)

- Fetches historical load data from your configured `load_today` sensor
- Optionally incorporates PV generation and temperature forecast data
- Trains a multi-layer neural network on your historical patterns
- Makes autoregressive predictions for 48 hours ahead in 5-minute intervals
- Fine-tunes periodically (every 2 hours by default) to adapt to changing patterns
- Validates predictions and falls back gracefully if accuracy is poor
- Publishes predictions to `sensor.predbat_load_ml_forecast`

**Important**: For best results, enable the Temperature component (`temperature_enable: true`) as temperature data significantly improves prediction accuracy.

For a detailed explanation of how the neural network works and comprehensive configuration guidance, see the [ML Load Prediction documentation](load-ml.md).

#### Configuration Options (load_ml)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `load_ml_enable` | Boolean | Yes | false | `load_ml_enable` | Set to `true` to enable ML load prediction |
| `load_ml_source` | Boolean | No | false | `load_ml_source` | Set to `true` to use ML predictions in Predbat battery planning |
| `load_ml_max_days_history` | Integer | No | 28 | `load_ml_max_days_history` | Maximum days of load history to fetch from HA on each poll (bounded by HA recorder retention) |
| `load_ml_database_days` | Integer | No | 90 | `load_ml_database_days` | Days of history to accumulate in the on-disk database (`predbat_ml_history.npz`); set to 0 to disable the database |
| `load_ml_retrain_interval_hours` | Integer | No | 2 | `load_ml_retrain_interval_hours` | Hours between training cycles (1–48); use 6 to 24 on slow hardware. Predictions still update every 30 minutes |

Note: **load_today**, **pv_today** and **car_charging_energy** `apps.yaml` configuration items are also used, but these should already be set in Predbat.

#### Configuration example (load_ml)

```yaml
predbat:
  # Enable ML load prediction
  load_ml_enable: true
  # Use the data in Predbat, can be false while exploring the predictions but not using them
  load_ml_source: true

  # Optional: days of history to fetch from HA each poll (default 28, limited by HA retention)
  # load_ml_max_days_history: 28

  # Optional: days of history to accumulate on disk for training (default 90)
  # load_ml_database_days: 90

  # Optional: hours between training cycles (default 2, range 1-48)
  # load_ml_retrain_interval_hours: 24

  # Optional but recommended: enable temperature forecasts
  temperature_enable: true
```

#### Understanding model status (load_ml)

The ML component tracks several status indicators:

- **not_initialized**: Model has not been created yet
- **training**: Model is currently training on historical data
- **active**: Model is trained and making predictions
- **validation_failed**: Predictions are disabled due to high validation error
- **stale**: Model hasn't been trained in 48+ hours and needs retraining

Check Predbat logs for training progress and validation metrics:

```text
ML Component: Starting initial training
ML Predictor: Training complete, final val_mae=0.3245 kWh
ML Component: Model status: active
```

#### Accessing predictions (load_ml)

ML load predictions are published to:

- `sensor.predbat_load_ml_forecast` - Contains 48-hour prediction in `results` attribute

Predbat automatically uses these predictions when making battery charge/discharge decisions.

#### For more information (load_ml)

See the comprehensive [ML Load Prediction documentation](load-ml.md) for:

- Detailed explanation of neural network architecture
- Training process and parameters
- Expected accuracy metrics
- Troubleshooting guide
- Advanced configuration options

---

## Managing Components

### Checking Component Status

You can check the status of all components through the web interface:

1. Open the web interface (default: `http://your-ha-ip:5052`)
2. Navigate to the **Components** page (`/components`)
3. View the status of each component:
   - **Enabled/Disabled** - Whether the component is configured
   - **Running/Stopped** - Current operational status
   - **Healthy/Unhealthy** - Whether the component is working correctly
   - **Last Updated** - When the component last successfully updated

### Restarting Components

Most components can be restarted if they encounter problems:

- Use the 'Restart' button on the Components page in the web interface
- Or restart Predbat entirely to restart all components

**Note:** Core components (Database Manager, Home Assistant Interface, and Home Assistant History) cannot be restarted individually and require a full Predbat restart.

### Editing Component Configuration

Click the Pencil icon next to a component to change the component configuration, e.g.:

![image](images/web-interface-component-configuration.png)

Once you save the component configuration the changes will be written to `apps.yaml` and Predbat and all components will be restarted.

### Viewing what a component discovered

Components that report to the [discovery catalogue](discovery-catalogue.md) show a teal ⓘ button next to the Pencil icon, and a **Discovery** line summarising what they found (for example "1 inverter" or "2 meters, 1 car"). Click either to see that component's devices:

- An at-a-glance summary for each device: its serial and other identifiers, model, firmware, ratings such as battery size, what it is (solar, battery), its capabilities (struck through when it lacks one), and which settings Predbat controls on it
- The full record, entities included, folded beneath it
- A link to the full Discovery page

A component that should report but has not says so instead, for example "has not reported yet" or "failed to load". The pop-up shows the same view as a bug report: identifiers are readable and email addresses are removed.

### Component Health

A component is considered healthy when:

- Its task is running
- It has updated within the last 60 minutes
- It reports no errors

If a component becomes unhealthy:

1. Check your configuration in `apps.yaml`
2. Verify API keys and credentials are correct
3. Check network connectivity
4. Review Predbat logs for error messages
5. Try restarting the component

---
