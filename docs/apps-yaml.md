# apps.yaml settings

The basic Predbat configuration is defined in the `apps.yaml` file.

Depending on how you installed Predbat the `apps.yaml` file will be held in one of three different directories in Home Assistant:

- if you have used the [Predbat app installation method](install.md#predbat-app-install), `apps.yaml` will be in the directory `/app_configs/6adb4f0d_predbat`,

- with the deprecated [HACS, Appdaemon app then Predbat installation method](install.md#predbat-installation-into-appdaemon), it's in `/config/appdaemon/apps/batpred/config/`, or

- if the deprecated combined AppDaemon/Predbat app installation method was used, it's in `/app_configs/46f69597_appdaemon-predbat/apps`.

You will need to use a file editor within Home Assistant (e.g. either the File editor or Studio Code Server apps)
to edit the `apps.yaml` file - see [editing configuration files within Home Assistant](install.md#editing-configuration-files-in-home-assistant) if you need to install an editor.

This section of the documentation describes what the different configuration items in `apps.yaml` do.

When you edit `apps.yaml`, the change will automatically be detected and Predbat will be reloaded with the updated file.
You don't need to restart Predbat app for your edits to take effect.

## Templates

You can find template configurations in the following location: <https://github.com/springfall2008/batpred/tree/main/templates>

The GivEnergy GivTCP template will be installed by default. It is set up for [GivTCP's REST API](#rest-interface-inverter-control), from which Predbat configures your inverter itself.
If you are not using GivTCP please copy [the correct template for your inverter](inverter-setup.md) into the directory
where your `apps.yaml` is stored, replacing the existing `apps.yaml` file, and modify it from there.

Please read [Inverter Setup](inverter-setup.md) for inverter control software and details of setting `apps.yaml` for non-GivEnergy inverters.

## Warning! apps.yaml file format

When editing the `apps.yaml` file you must ensure that the file remains correctly formatted.  YAML files are especially finicky about how the file contents are indented
and it's very easy to end up with an incorrectly formatted file that will cause problems for Predbat.

The [YAML Basics from This Smart Home](https://www.youtube.com/watch?v=nETF43QJebA) is a good introduction video to how YAML should be correctly structured but as a brief introduction:

At the start of the `apps.yaml` file is the Predbat module definition:

```yaml
pred_bat:
  module: predbat
  class: PredBat
```

YAML can be thought of as a tree structure with 'pred_bat' at the top of the tree and everything else, e.g. 'module' and 'class' being children of the pred_bat tree.

Each child entry must be indented by two spaces under the parent it follows, so 'module' and 'class' are thus children of 'pred_bat'.

The YAML file consists of configuration item, a colon, and then the configuration value, for example, timezone is a child configuration item under the over-arching 'pred_bat' parent:

```yaml
  timezone: Europe/London
```

If the configuration item is a list of values, each of the list values appears on a new line, indented by a further two spaces, a dash, and then the value.
For example, car_charging_response is a child of 'pred_bat' and consists of two values, 'yes' and 'no':

```yaml
  car_charging_now_response:
    - 'yes'
    - 'on'
```

Child entries can have children of their own, so for example rates_import_override is a child of the overarching 'pred_bat', and it has children configuration items of its own being 'start', 'end' and 'rate':

```yaml
  rates_import_override:
    - start: '13:00:00'
      end: '14:00:00'
      rate: 0
```

The indentation of children being two spaces indented from their parents and there being two spaces before the dash are especially critical. It's easy to mis-edit and have one or three spaces which isn't valid YAML.

CAUTION: If you are configuring a child entry with children of its own, then the sub-children all follow under a single hyphen and  must NOT be individually hyphenated.  i.e.:

```yaml
forecast_solar:
  - postcode: SW1A 2AB
  - kwp: 4.0
  - azimuth: 148
  - declination: 30
  - efficiency: 0.90
```

Is invalid YAML for Predbat, it must be entered as:

```yaml
forecast_solar:
  - postcode: SW1A 2AB
    kwp: 4.0
    azimuth: 148
    declination: 30
    efficiency: 0.90
```

NB: the sequence of entries in `apps.yaml` doesn't matter, as long as the YAML itself is structured correctly you can move things and edit things anywhere in the file.

## Configuration items, entities, lists and regular expressions

In the `apps.yaml` template you will see different configuration entries for Predbat:

- There are entries setting the Predbat configuration item to a fixed value, e.g.:

```yaml
  template: true

  load_filter_threshold: 30
```

sets the configuration item **template** to the value `true` and **load_filter_threshold** to the value `30`.

- Entries where the Predbat configuration item is set to point to a Home Assistant sensor name, e.g.:

```yaml
  battery_temperature_history: sensor.givtcp_battery_stack_1_battery_temperature
```

sets the configuration item **battery_temperature_history** to the Home Assistant sensor name `sensor.givtcp_battery_stack_1_battery_temperature`.  You should verify that the sensor name is correct and matches your HA setup.

- Entries where the Predbat configuration item is a list of values, e.g.:

```yaml
  givtcp_rest:
    - 'http://homeassistant.local:6345'
    - 'http://homeassistant.local:6346'
```

note the list items appear on separate lines beneath the configuration item name, with each entry being indented by two spaces, a dash, a space and then the configuration value.

- Entries where the Predbat configuration item includes a variable name set earlier in `apps.yaml` that is then expanded, e.g.:

```yaml
  dno_region: "A"
  compare_list:
    - id: 'igo_fixed'
      name: 'Intelligent GO import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/INTELLI-VAR-24-10-29/electricity-tariffs/E-1R-INTELLI-VAR-24-10-29-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
```

the configuration item **dno_region** is firstly set to `A` and then that region name is expanded in the configuration of the Octopus URL's.

- Entries that are regular expressions that are used to link Predbat to Home Assistant entity names where the entity name isn't precisely known.  They're used for example for connecting Predbat to the Solcast integration where the sensor names may vary, and to the Octopus integration where the sensor names contain your account id or MPAN (and are thus not fixed):

```yaml
  metric_octopus_import: 're:(sensor.(octopus_energy_|)electricity_[0-9a-z]+_[0-9a-z]+_current_rate)'
```

in this configuration item, the 're:()' denotes a regular expression and **metric_octopus_import** will be set to a Home Assistant sensor name that:

- starts with 'sensor.'
- then optionally next contains 'octopus_energy_'
- then has to contain 'electricity_'
- then contains a string of numbers and letters (that's the `[0-9a-z]` bit) followed by an underscore, another string of numbers and letters
- and finally ends with '_current_rate'

As another example, the configuration entry for the Solcast day 3 forecast follows the same approach of matching a sensor name that starts with 'sensor.', has an optional 'solcast_', an optional 'pv_forecast_', then has 'forecast_' and must end with either 'day_3' or 'd3':

```yaml
  pv_forecast_d3: re:(sensor.(solcast_|)(pv_forecast_|)forecast_(day_3|d3))
```

## Checking your apps.yaml

Syntax errors will be highlighted by the Home Assistant editor or via other YAML-aware editors such as VSCode.

Once you have completed your `apps.yaml` and started Predbat you may want to open the Predbat Web Interface and click on 'Apps' at the top. Review any items shown
in a red background as those do not match (it's okay for a 2nd inverter not to match if you only have one configured). Regular expressions that do not
match can be ignored if you are not supporting that feature (e.g. Car SoC if you don't have a car).

As an example these do not match and are shown in the web interface in red, I'm ignoring them as I only have one inverter and I'm using
the Predbat internal Solcast rather than the external integration:

![image](https://github.com/user-attachments/assets/0eda352c-c6fc-459c-abda-5c0de0b2372b)

## Storing secrets

Predbat supports the Home Assistant [secrets mechanism](https://www.home-assistant.io/docs/configuration/secrets/) for storing sensitive information like API keys, passwords, and tokens.

### Using secrets.yaml

Create a `secrets.yaml` file in one of these locations (checked in order, only the first one is read):

1. Path specified in `PREDBAT_SECRETS_FILE` environment variable
2. `secrets.yaml` in the same directory as your `apps.yaml`
3. `/homeassistant/secrets.yaml` (standard Home Assistant location)

The `secrets.yaml` file contains key-value pairs of your secrets, e.g.:

```yaml
octopus_api_key: "sk_live_abc123xyz..."
solcast_api_key: "def456uvw..."
```

### Referencing secrets in apps.yaml

Use the `!secret` tag followed by the secret key name in your `apps.yaml`. You only need to enter the keys you are using:

```yaml
pred_bat:
  module: predbat
  class: PredBat

  ha_key: !secret ha_key  # Home Assistant Long-Lived Access Token
  octopus_api_key: !secret octopus_api_key  # Octopus API key (if using Octopus direct)
  solcast_api_key: !secret solcast_api_key  # Solcast API key (if using Solcast direct)
  forecast_solar:
    - api_key: !secret forecast_solar_api_key  # Forecast.solar API key, per array (if using a paid Forecast.solar account)
  ge_cloud_key: !secret ge_cloud_key  # GivEnergy API key (if using GE Cloud)
  fox_key: !secret fox_key  # Fox ESS API key and username (if using Fox Cloud)
  myenergi_api_key: !secret myenergi_api_key  # myenergi API key (if using the myenergi direct transport)
  deye_app_id: !secret deye_app_id  # DeyeCloud developer app id (if using DEYE Cloud)
  deye_app_secret: !secret deye_app_secret  # DeyeCloud developer app secret (if using DEYE Cloud)
  deye_username: !secret deye_username  # DeyeCloud account e-mail/username (if using DEYE Cloud)
  deye_password: !secret deye_password  # DeyeCloud account password (if using DEYE Cloud)
  enphase_username: !secret enphase_username  # Enphase Enlighten account e-mail (if using Enphase Cloud)
  enphase_password: !secret enphase_password  # Enphase Enlighten account password (if using Enphase Cloud)
  enphase_site_id: !secret enphase_site_id  # Enphase Enlighten site id, optional (if using Enphase Cloud)
  enphase_automatic: True  # Automatically configure Predbat inverter settings (if using Enphase Cloud)
  enphase_automatic_ignore_pv: False  # Skip PV sensors during automatic configuration (if using Enphase Cloud)
  axle_api_key: !secret axle_api_key  # Axle API key (if using Axle VPP)
  kraken_key: !secret kraken_key  # Kraken API key (if using Kraken component)
  kraken_password: !secret kraken_password  # Kraken password (if using Kraken component)
  solis_api_key: !secret solis_api_key  # Solis Cloud API key (if using Solis Cloud)
  solis_api_secret: !secret solis_api_secret  # Solis Cloud API secret (if using Solis Cloud)
  solax_client_id: !secret solax_client_id  # SolaX Cloud client id (if using SolaX Cloud)
  solax_client_secret: !secret solax_client_secret  # SolaX Cloud client secret (if using SolaX Cloud)
  sunsynk_username: !secret sunsynk_username  # Sunsynk Connect e-mail (if using Sunsynk Cloud)
  sunsynk_password: !secret sunsynk_password  # Sunsynk Connect password (if using Sunsynk Cloud)
  sigenergy_app_key: !secret sigenergy_app_key  # Sigenergy app key (if using Sigenergy Cloud)
  sigenergy_app_secret: !secret sigenergy_app_secret  # Sigenergy app secret (if using Sigenergy Cloud)
  sigenergy_ca_pem: !secret sigenergy_ca_pem  # Sigenergy CA certificate (if using Sigenergy Cloud)
  sigenergy_client_pem: !secret sigenergy_client_pem  # Sigenergy client certificate (if using Sigenergy Cloud)
  sigenergy_client_key: !secret sigenergy_client_key  # Sigenergy client private key (if using Sigenergy Cloud)
  alphaess_app_id: !secret alphaess_app_id  # AlphaESS developer AppID (if using AlphaESS Cloud)
  alphaess_app_secret: !secret alphaess_app_secret  # AlphaESS developer AppSecret (if using AlphaESS Cloud)
  teslemetry_key: !secret teslemetry_key  # Teslemetry token (if using Teslemetry)
  ohme_login: !secret ohme_login  # Ohme account e-mail (if using Ohme direct)
  ohme_password: !secret ohme_password  # Ohme account password (if using Ohme direct)
  wallbox_username: !secret wallbox_username  # Wallbox account e-mail (if using Wallbox direct)
  wallbox_password: !secret wallbox_password  # Wallbox account password (if using Wallbox direct)
  hypervolt_username: !secret hypervolt_username  # Hypervolt account e-mail (if using Hypervolt direct)
  hypervolt_password: !secret hypervolt_password  # Hypervolt account password (if using Hypervolt direct)
```

If a credential-like value (matching a key name containing `_key`, `password`, `secret` or `token`) is found written directly in `apps.yaml` instead of via `!secret`, Predbat logs a warning and lists the affected item(s) on the [web interface](web-interface.md) apps.yaml page. This is a warning rather than a validation error - the configuration still works, but moving the value into `secrets.yaml` keeps it out of `apps.yaml`, which is more likely to end up shared, backed up or attached to a bug report.

When Predbat loads, it will automatically replace `!secret octopus_api_key` with the actual value from `secrets.yaml`.

If a secret is referenced in `apps.yaml` but not found in `secrets.yaml`, Predbat will log a warning and the configuration item will be set to `None`.

### Benefits of using secrets

- Keeps sensitive information separate from configuration files
- Makes it safer to share your `apps.yaml` for troubleshooting
- All secrets stored in one centralized location
- Compatible with Home Assistant's secrets system

### Redaction in logs and debug files

Credential values - whether stored in `secrets.yaml` and referenced with `!secret`, or written directly in `apps.yaml` - are masked wherever Predbat writes them out: `predbat.log`, a `predbat_debug_*.yaml` file, and the apps.yaml downloads on the [web interface](web-interface.md). This happens at the point each line is written, not only when a file is later downloaded, so the on-disk files themselves never carry the plaintext value - including if you copy `predbat.log` directly off a Samba share rather than downloading it through Predbat.

A masked value appears with a label naming which credential it was, e.g. `<octopus_api_key>`, rather than a generic placeholder, so a log line stays useful for diagnosing a problem without ever showing the value itself.

#### redact_strings and redact_strings_labelled

Predbat can only recognise a value as a credential by its `apps.yaml` key name (`_key`, `password`, `secret`, `token`) or from the list of account/meter/serial-number-style identifiers it knows about internally. It has no way to know that a value coming from a third-party Home Assistant integration - an MPAN embedded in a sensor's `entity_id` or attributes, say - is sensitive. For anything like that, list the value yourself, preferably with `redact_strings_labelled` - a name -> value mapping, so the masked line reads with your own label instead of a generic one:

```yaml
pred_bat:
  redact_strings_labelled:
    my_mpan: "1234567890123"  # e.g. an MPAN surfaced by a third-party integration
```

That masks as `<my_mpan>` wherever it appears. If you don't need a label, `redact_strings` is a bare list instead:

```yaml
pred_bat:
  redact_strings:
    - "1234567890123"
```

Each entry there is masked generically as `<redact_strings>`. As with any other credential, you can reference a `!secret` here too rather than writing the value inline. Both settings are themselves masked wholesale if they ever appear in a debug dump, so the denylist doesn't leak the very values (or, for the labelled form, the label names) it exists to hide.

## Basics

Basic configuration items

### prefix

Set to the prefix name to be used for all entities that Predbat creates in Home Assistant. Default 'predbat'. Unlikely that you will need to change this.

```yaml
prefix: predbat
```

### timezone

Set to your local timezone, the default is Europe/London. It must be set to a
[valid Python time zone for your location](https://gist.github.com/heyalexej/8bf688fd67d7199be4a1682b3eec7568)

```yaml
timezone: Europe/London
```

### currency_symbols

Sets your symbol to use for your main currency e.g. £, € or $ and for 1/100th unit e.g. p or c. You must define both currency_symbol entries.

```yaml
  currency_symbols:
    - '£'
    - 'p'
```

### currency_scale

Optional, default 1. Predbat plans in your minor currency unit (pence, cents, øre, haléř...), and the ranges of its money settings,
such as **input_number.predbat_metric_min_improvement_export**, were chosen in pence.
If your minor unit is worth much less than a penny the top of those ranges can be too small to be a useful threshold,
e.g. the 50 limit on the metric_min_improvement settings is only 0.50 CZK.

Set `currency_scale` to roughly how many of your minor units make one penny, and the minimum and maximum of every setting measured in your minor unit
(the `p`, `p/kWh` and `p/kg` settings) is multiplied by it when Predbat starts, e.g. for Czech koruna (about 29 haléř to the penny):

```yaml
  currency_scale: 29
```

Only the ranges change. The defaults and the values you have already set stay as they are, so you still need to raise the thresholds yourself
to what suits you - multiplying the defaults by the same factor is a good starting point.
Values below 1 are ignored, as they would narrow the ranges and cut back settings you have already made.

### template

Initially set to `true`, this is used to stop Predbat from operating until you have finished configuring your `apps.yaml`.
Once you have made all other required changes to `apps.yaml` this line should be deleted or commented out:

```yaml
  template: true
```

### Home Assistant connection

Predbat talks directly to Home Assistant.

If you are using a standard Predbat app then this will be automatic and you should normally not need to set this.
If you find you get issues where Predbat cannot communicate with Home Assistant after running for a long period of time and you get web socket errors, then creating a HA access key as described below can resolve this.

If you run Predbat in a Docker container then you will need to set the URL or IP address of Home Assistant and an access key.

The access key is a long-lived security access token you can create inside Home Assistant:

- Click on your user initials (bottom left) in HA;
- Click the Security tab
- Scroll to the bottom of the security screen and under 'Long-lived Access tokens', click 'Create Token' then copy the generated access token into ha_key in apps.yaml

![image](https://github.com/springfall2008/batpred/assets/48591903/da5916ce-4630-49b4-a265-81e8e010ff86)

```yaml
  ha_url: 'http://homeassistant.local:8123'
  ha_key: !secret ha_key
```

Keep `ha_key` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

*TIP:* You can replace *homeassistant.local* with the IP address of your Home Assistant server if you have it set to a fixed IP address.
This will remove the need for a DNS lookup of the IP address every time Predbat talks to Home Assistant and may improve reliability as a result.

### threads

If defined sets the number of threads to use during plan calculation, the default is 'auto' which will use the same number of threads as you have CPUs in your system.

Predbat batches each group of simulations into a single call to the C++ prediction kernel, which then
spreads them across this many threads. Results do not depend on the thread count - the same plan is
produced at any setting - so this only trades CPU for planning time.

Valid values are:

- 'auto' - Use the same number of threads as your CPU count
- '0' - Clamped up to a single kernel thread, i.e. each batch is simulated serially
- 'N' - Use N threads, recommended values are between 2 and 8

```yaml
  threads: auto
```

### log_count

Sets how many Predbat log files to keep, including the live `predbat.log`. The default is 10, so
`predbat.log` plus nine rotated copies. Valid values are 2 to 100.

Predbat rotates the log when it reaches 10MB: `predbat.log` becomes `predbat.01.log`, the old
`predbat.01.log` becomes `predbat.02.log`, and so on, with anything past `log_count` deleted.
Raising this keeps more history at the cost of disk space - each file can reach 10MB, so
`log_count: 100` can use around 1GB.

Rotated logs are numbered with two digits (`predbat.01.log` through `predbat.99.log`) so that a
directory listing sorts them in rotation order. Older Predbat versions used single digits
(`predbat.1.log`); those files are still read, and are renamed to the two-digit form as they
rotate, so nothing is lost on upgrade and no manual clean-up is needed.

```yaml
  log_count: 10
```

### enable_coarse_fine_levels

Controls the two-pass coarse/fine optimisation algorithm for improved planning performance. The default is `true` (enabled).

When enabled, Predbat uses a two-pass optimisation strategy:

- **Coarse pass**: Quickly evaluates a reduced set of slot length combinations to identify approximately optimal charge/export window sizes
- **Fine pass**: Refines the search by focusing only on slot lengths near those identified as optimal

This significantly reduces planning time while maintaining near-optimal results. You can disable this by setting it to false if needed.

```yaml
  enable_coarse_fine_levels: true
```

### prediction_kernel_enable

Enables a compiled C++ prediction kernel that replaces Predbat's Python simulation engine for the vast majority of the scenario evaluations run during planning, giving a significant (several-times) speedup with identical results.

The default is `true` but if it fails to load the correct binary it will automatically fall back to the python version. It can be disabled in the event of a problem with:

```yaml
  prediction_kernel_enable: false
```

Notes:

- This is an `apps.yaml`-only setting - there is no HA switch for it.
- Predbat automatically falls back to the Python engine if the compiled kernel isn't available for your system's CPU architecture, so it is always safe to enable.
- Predbat logs its status once per plan cycle, e.g. `Prediction kernel: enabled and active (...)` or `Prediction kernel: enabled but NOT available (...) - falling back to the Python engine` - check your Predbat log if you enable this and want to confirm it's actually being used.
- Results are bit-for-bit identical to the Python engine; this option only affects performance, not the plan produced.

### Web interface

Docker users can change the web port for the Predbat web interface by setting **web_port** to a new port number. The default port of 5052 must always be used for the Predbat app.

```yaml
  web_port: 5052
```

If you do not use the web interface you can turn it off entirely by setting **web_enable** to `false`. Predbat then does not start the web server or open its port, so nothing on your network can reach it.

```yaml
  web_enable: false
```

- The default is `true`, and leaving it out keeps the web interface on.
- With the web interface off the Predbat app's **Open Web UI** button and its Home Assistant sidebar panel stop working, as they open this same web interface. Remove the setting (or set it back to `true`) and restart Predbat to turn it on again.
- The MCP server (`mcp_enable`) is separate and is not affected.

To stop accidental changes to your settings from the web interface (for example from other devices on your network) you can set a username and password with **web_username** and **web_password**.
It is best to keep the password in `secrets.yaml`:

```yaml
  web_username: admin
  web_password: !secret web_password
```

When both are set the browser asks for a login before it will open the WhatIf, Chat, Settings (Apps, Config, Components, Editor) and Advanced (Discovery, Browse, Internals, Kraken API Key) pages, the debug and download pages, or save any change (plan and rate overrides, restarts and so on).
The views that only show data (Dash, Metrics, Plan, Charts, Entities, Compare and Log) can still be opened without a login.
There is a single login with no different levels of access.

- The login is HTTP Basic authentication, which is not encrypted, so on a network you do not trust put the web interface behind an HTTPS reverse proxy.
- The login stops unauthenticated access, such as other devices on your network or a vulnerability scanner. Once you have logged in your browser re-sends the credentials automatically, so a malicious web page you visit in the same browser could still submit a change (cross-site request forgery). Only a proxy with token-based authentication, or not exposing the web interface at all, closes that.
- If only one of the two is set then every protected page is refused until you set the other.
- Leave both unset (the default) for no login, which is what you need when using Predbat through Home Assistant ingress or behind your own authentication proxy.
- The `/api/ping`, `/api/status`, `/api/state` (read), `/api/log`, `/api/entities` and `/metrics` data endpoints are not protected, nor is the `/images` route.
- The `/api/login` request, used to set a session cookie when Predbat is behind a reverse proxy, is also not protected. It does not change any setting.
- Pages added by plugins are only protected for changes (POST), not for viewing.

### notify_devices

A list of device names to notify when Predbat sends a notification. The default is just 'notify' which contacts all mobile devices

```yaml
  notify_devices:
    - mobile_app_treforsiphone12_2
```

### days_previous

Predbat needs to know what your likely future house load will be to set and manage the battery level to support it.
days_previous defines a list (which has to be entered as one entry per line) of the previous days of historical house load that are to be used to predict your future daily load.<BR>
By default, [days_previous_auto](#days_previous_auto-weighted-historical-load-forecast) is enabled, in which case days_previous only sets the size (in days) of the history window that's searched - see below for details.
If you disable days_previous_auto, it's recommended that you set days_previous so Predbat calculates an average house load using multiple days' history so that 'unusual' load activity (e.g. saving sessions, "big washing day", etc) get averaged out.

For example, with days_previous_auto disabled, if you want Predbat to average house load for the past week:

```yaml
  days_previous:
    - 2
    - 3
    - 4
    - 5
    - 6
    - 7
    - 8
```

Or if you want Predbat to take the average of the same day for the last two weeks:

```yaml
  days_previous:
    - 7
    - 14
```

 Or to just assume that house load on a particular day is the same as the same day of last week (not recommended):

```yaml
  days_previous:
    - 7
```

Further details and worked examples of [how days_previous works](#understanding-how-days_previous-works) are covered at the end of this document.

#### days_previous_auto (weighted historical load forecast)

**days_previous_auto** switches house-load prediction from the fixed list/weighting approach above to a
weighted-bucket forecast, and is `True` by default:

```yaml
  days_previous_auto: True
```

Set it to `False` in `apps.yaml` if you want to go back to the fixed **days_previous**/**days_previous_weight**
averaging described above:

```yaml
  days_previous_auto: False
```

In this mode Predbat ignores the fixed averaging and instead builds a forward load forecast from **all** of
the load history within the search window (without padding when fewer days exist). The window is taken from
`max(days_previous)`, or 7 days when `days_previous` is not set, capped at 30 days. This is more robust when
there are gaps in your history or when your usage pattern has changed (for example when returning from
holiday), because it no longer depends on a small number of specific days all being present and
representative.

Each historical 5-minute sample is combined into a weighted average for the matching time-of-day. Only samples
whose [holiday mode](customisation.md#holiday-mode) state matches that of the day being predicted are averaged
at all - a sample recorded while you were away tells you nothing about a day you are at home, and vice versa.
The historical holiday state is reconstructed from the recorded history of `holiday_days_left`, and is matched
per 5-minute sample rather than per whole day, so switching holiday mode on or off mid-day is handled correctly.

The weight of each matching sample is the product of two factors:

- **Weekday** - 1.0 if the historical day is the same day of the week as today; 0.7 if it is a different day
  but both are weekdays or both are weekend days; 0.5 if one is a weekday and the other a weekend day. This
  is held at 1.0 between two holiday days, as holiday load has no weekday pattern to match.
- **Age** - 0.9 for yesterday, reducing by 0.03 per day down to a floor of 0.1 (reached after about a
  month), so recent days count for more.

The holiday state is evaluated for the day each forecast slot falls on, not just for today, so the day you
travel home is planned against your normal load even while you are still away.

If a time-of-day has no matching history at all - the first 24 hours of a holiday, or a return from a holiday
longer than the search window - Predbat falls back to the weighted average of every day, scaled by
[**input_number.predbat_holiday_load_scaling**](customisation.md#holiday-mode) (or divided by it when you are
back home). This is what makes holiday mode act from the moment you switch it on, rather than waiting a day
for holiday history to accumulate.

Buckets with no recorded data (zero) are ignored entirely so gaps in the history do not drag the estimate
down.

On a new install, some times of day won't have been recorded on any previous day yet - for example the hours
before Predbat was installed part-way through yesterday, or every hour when it was installed today. For those
times Predbat uses today's load instead, so you don't have to wait for a full day of history:

- If that time of day has already passed today, today's load at that time is used. This is how tonight's
  forecast picks up this morning's overnight load.
- Otherwise, once at least an hour has been recorded, the average of all the load recorded so far is used.
  The first hours after an install may not be typical of the whole day, but this is a better guess than base
  load and it improves every cycle.
- With less than an hour recorded, the [base load](#base-load) is used.
- The hours earlier today before Predbat was installed also stay at base load. That way the
  [in-day adjustment](customisation.md#battery-margins-and-metrics-options) isn't thrown off by comparing a forecast for those hours against
  load that was never recorded.

As with every other sample, the base load is applied as a minimum and holiday mode is matched or scaled. Today
is only used while no previous day has data for that time of day, so once a full day is recorded the forecast
works exactly as described above.

As with Load ML, this replaces the normal days_previous averaging; if [Load ML](load-ml.md) is enabled
it takes precedence over `days_previous_auto`.

Because the holiday matching above already accounts for [holiday mode](customisation.md#holiday-mode) when
`days_previous_auto` is enabled, Predbat does not separately force days_previous to `1` while holiday mode is
active (unlike when `days_previous_auto` is disabled).

Do keep in mind that Home Assistant only keeps 10 days of history by default, so if you want to access more than this for Predbat you might need to increase the number of days of history
kept in HA before it is purged by editing and adding the following to the `/homeassistant/configuration.yaml` configuration file and restarting Home Assistant afterwards:

```yaml
recorder:
  purge_keep_days: 14
```

*Note:* If you are using [Load ML](load-ml.md) then Predbat uses the Load ML forecast and does not use days_previous in its forecasting.

**days_previous_weight** - A list (again with one entry per line) of weightings to be applied to each of the days in days_previous.

For example, to apply a 100% weighting for the first-day entry in days_previous, but only a 50% weighting to the second day in days_previous:

```yaml
  days_previous_weight:
    - 1
    - 0.5
```

The default value is 1, and all history days are equally weighted, so if you don't want to weight individual days you can simply use:

```yaml
  days_previous_weight:
    - 1
```

### forecast_hours

the number of hours that Predbat will forecast, 48 is the suggested amount, although other values can be used
such as 30 or 36 if you have a small battery and thus don't need to forecast 2 days ahead.

```yaml
  forecast_hours: 48
```

### marginal_forecast_hours

How many hours ahead the [marginal energy cost](output-data.md#marginal-energy-cost-data) matrix looks. After each plan Predbat works out what extra load would cost
by re-running the plan with load added in one-hour windows that start every 2 hours from now, up to and including this many hours ahead.
The default is 12, which gives 7 windows (now, +2h, ... +12h); an odd value rounds down to the window before it, so 13 gives the same 7 windows.

The maximum is 23 hours (windows up to +22h), and larger values are reduced to 23. The matrix and the `grid_import`/`grid_export` attributes are keyed on the
window's start time as HH:MM, so a window 24 hours ahead would have the same key as the window starting now and would replace it.

The windows also stop at the end of the plan: a window is only calculated if its hour of extra load ends inside the period the plan is costed over, which is at least
[forecast_plan_hours](customisation.md#calculation-options) (24 by default). If you have lowered `forecast_plan_hours` below the marginal horizon, the later windows are left out
of the matrix rather than shown as free, and the log says how far the matrix reaches.

Each window is run at four load levels, and each run is a full plan prediction, so the work grows with the number of windows: the default runs 28 what-if predictions
every time the plan is calculated, and 23 runs 48. On low-powered hardware a larger value makes each plan calculation take longer. If you don't use the
marginal cost sensors, setting 0 cuts the work to the 4 runs for the "now" window, which still drives the `rate_now_*` attributes and the cheap/moderate binary sensors.

A Predbat gateway hub's live display carries the matrix only while its data packet fits the 1400-byte limit, so more windows make it more likely the display drops the matrix.

```yaml
  marginal_forecast_hours: 12
```

### plan_random_delay

Can set the maximum number of seconds of delay when recalculating the plan after it expires. The exact delay will be between 0 and this value.
The default is 0.

When set above 0 it also spreads out the Octopus/Kraken billing reads shown in the History view: the first read after Predbat starts waits a random 0-30 minutes,
and each day's billing query waits a further random 0-60 seconds, so many installations restarted together don't all query the supplier at once.
Each wait between billing reads is also three hours give or take a random amount of up to 27 minutes, so installations whose reads once lined up drift apart again.

```yaml
  plan_random_delay: 30
```

### predbat_repository

**Advanced** - for testing against a fork of Predbat. The **select.predbat_update** drop-down lists the released versions of Predbat, which always come from the official repository (`springfall2008/batpred`),
and **main**, which by default is the main branch of the official repository.
You can set `predbat_repository` (format `owner/repo`) to get **main** from your own fork instead:

```yaml
  predbat_repository: your-github-user/batpred
```

- Only **main** (and the [predbat_branch](#predbat_branch) entry) use this setting, the released versions are always read from the official repository.
- If `switch.predbat_auto_update` is on, Predbat may re-install the latest release a few minutes after `main` is installed. Turn auto update off while testing.
- You can also set the environment variable `PREDBAT_REPOSITORY` (same `owner/repo` format), `predbat_repository` in `apps.yaml` takes priority.

### predbat_branch

**Advanced** - for testing branches of Predbat, for example a pull request you are working on. Setting `predbat_branch` adds extra entries to the **select.predbat_update** drop-down, `branch: <your branch name>`,
which install that branch. It can be a single branch or a list, so you can switch between several:

```yaml
  predbat_repository: your-github-user/batpred
  predbat_branch:
    - fix/my-feature
    - feat/another-feature
```

or for just one branch:

```yaml
  predbat_branch: fix/my-feature
```

- Each branch is installed from `predbat_repository`, or from the official repository if `predbat_repository` is not set.
- `predbat_branch` only adds entries to the drop-down. It does not change what **main** is, which is the main branch of `predbat_repository` (or of the official repository if that is not set), and the released versions always come from the official repository.
- Branch names can contain letters, numbers, `.`, `_`, `-` and `/`. A branch with any other character in its name is not offered, and a warning is written to the Predbat log.
- The drop-down holds a maximum of 25 entries in total. This includes **main**, your branches and then as many of the most recent Predbat releases as will fit.
At most 10 branches are shown, any more are ignored (with a warning in the log), and the more branches you add the fewer older releases appear in the drop-down.
- The branch is downloaded when you select it, so if you push more changes to the branch, select the entry again to pick them up.
- The drop-down is built when Predbat starts, so restart Predbat after changing `predbat_branch`.
- If `switch.predbat_auto_update` is on, Predbat may re-install the latest release a few minutes after a branch is installed. Turn auto update off while testing a branch.
- To go back to normal operation remove `predbat_branch` and `predbat_repository` from `apps.yaml`, restart Predbat and select a released version.

## Inverter information

The template `apps.yaml` for each inverter type comes pre-configured with regular expressions that should auto-discover the Home Assistant entity names for that inverter type.

If you have more than one inverter or entity names are non-standard then you will need to edit `apps.yaml` for your inverter entities.

### GivEnergy Cloud Direct

Predbat now supports direct communication with the GivEnergy cloud services instead of local control via GivTCP to your inverter.

Log into the GivEnergy Portal web site and [create an API key](#givenergy-cloud-data) and copy it into the **ge_cloud_key** setting in `apps.yaml`.

If you set **ge_cloud_automatic** to true, the number of inverters and their settings will be configured automatically and any inverter/battery configuration in `apps.yaml` will be ignored.
Or, if you set **ge_cloud_automatic** to false then you configure your inverters in `apps.yaml` yourself.
**ge_cloud_serial** is now optional while GivEnergy Cloud Direct is running: GE Cloud Data takes the serial of the inverter GE Cloud finds (see [GivEnergy Cloud Data](#givenergy-cloud-data)).
Set it only to choose a different serial for the cloud data. A **ge_cloud_serial** you set in `apps.yaml` is also one of the ways discovery
recognises that the inverter you configured by hand in slot 0 is the one GE Cloud found, so with **ge_cloud_automatic** on it takes that slot over
rather than configuring the inverter twice (see [Takeover](discovery-catalogue.md#takeover)).

If you set **ge_cloud_data** to false then Predbat will use the local Home Assistant data for history rather than the cloud data;
you will need to wait until you have a few days of history established (at least **days_previous** days) before this will work correctly.

```yaml
  ge_cloud_direct: true
  ge_cloud_automatic: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_data: true
  ge_cloud_load_today_ignore: false
```

Keep `ge_cloud_key` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

- **ge_cloud_load_today_ignore** - Optional, defaults to false. When set to `true`, Predbat will override the **ge_cloud_automatic** setting and use the **load_today** sensor configured in `apps.yaml`.
This can be useful if the **load_today** data in the GivEnergy Cloud does not accurately reflect your house load (e.g. multiple inverters that share load) and you want to use a custom load_today sensor.  All other sensors will use either the `apps.yaml` entries or the GivEnergy Cloud entities depending upon **ge_cloud_automatic**.

- **ge_cloud_automatic_shared_ct** - Optional, defaults to false. When set to `true`, Predbat will treat multiple inverters as sharing a single physical CT clamp for grid and load measurement.
In this mode only the first inverter's grid and load readings are used (the rest are zeroed out), preventing double-counting of grid import/export and house load.
Use this if you have two or more inverters connected to a single CT clamp and Predbat is not detecting the shared CT automatically (e.g. your inverters have no external dedicated meters, so the cloud API does not report duplicate meter serials).
See also **ge_cloud_automatic_split_ct** which takes priority over this setting if both are set.

- **ge_cloud_automatic_split_ct** - Optional, defaults to false. When set to `true`, Predbat will treat each inverter as having its own independent CT clamp, summing all inverters' grid and load readings.
Use this to override automatic shared-CT detection if Predbat incorrectly identifies your system as sharing a CT clamp (e.g. when duplicate meter serials are reported by the cloud API but the inverters actually have separate CT clamps).
This setting takes priority over **ge_cloud_automatic_shared_ct** if both are set.

- **gateway_display_only** - Optional, defaults to false. Set to `true` to send prices, costs and the plan timeline to a paired Hub while another integration controls the battery.
The Hub does not need a discovered inverter. This mode does not configure inverter or EV charger entities, change the selected inverter integration, or publish commands or executable schedules.
Keep the Hub in enforced standby (including passive mode on supported firmware) before enabling this option or handing control to another integration. The option only prevents this Predbat component from sending writes; it cannot stop an old schedule or autonomous fallback already running on the Hub.
The existing firmware still needs a local inverter connection for live power flow and battery readings; cloud-fed live readings and pairing without inverter discovery are separate changes.
This is a display option, not automatic backup switching.

- **gateway_shared_ct** - Optional, defaults to true. The equivalent of **ge_cloud_automatic_shared_ct** for inverters controlled through the Predbat Gateway.
When `true`, Predbat treats multiple inverters as sharing a single physical CT clamp for grid and load measurement,
so only the first inverter's grid and load power readings are used (the rest are zeroed out), preventing double-counting of grid import/export and house load.
The import, export and load energy for the day are likewise taken from the first inverter only.
Battery and solar readings are unaffected and are still taken from, and added up across, each inverter.
This is the usual arrangement for two or more inverters with no EMS or Gateway coordinating them. The Predbat Gateway cannot detect how the CT clamps are fitted, so
set this to `false` if each of your inverters has its own CT clamp measuring a separate supply; Predbat then adds up the grid and load power, and the import, export and load energy, of every inverter.
It has no effect with a single inverter.

- **gateway_integrate_power** - Optional, defaults to false. When set to `true`, Predbat works out today's import, export and house load itself from the power readings, rather than using the Predbat Gateway's energy counters.
Use this where the Gateway's daily import, export or load figures are wrong for your inverters. GivEnergy AC-coupled inverters sharing a single CT clamp are one known case, and there you would set this together with **gateway_shared_ct**.
Grid power is split into import and export and each is added up over the day, the battery power of every inverter is added up as charge and discharge in the same way, and the house load is then
solar + import - export + battery discharge - battery charge. Solar still comes from the Gateway's **pv_today** counters, added up across the inverters.
With **gateway_shared_ct** the grid power of the first inverter is used; without it the grid power of every inverter is added together.
These figures return to zero at midnight and also restart from zero if Predbat is restarted during the day.

The Predbat Gateway used to move only the displayed **switch.predbat_inverter_hybrid**; Predbat's discovery now sets the value the planner uses from the models the Gateway reports
(for example an All-in-One behind a hub turns it off) - see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting). A value you set by hand is put back on the next changed report (including after every restart).

- **ge_cloud_automatic_split_pv** - Optional, defaults to false. When set to `true`, Predbat will also include any standalone PV-only inverters (e.g. a GivEnergy AC-coupled PV inverter with no battery attached) in **pv_today** and **pv_power**, in addition to the battery inverters.
Use this if you have a separate PV-only inverter alongside your battery inverter(s) and want its solar generation included in Predbat's totals. Leave this off (the default) if your battery inverters already report all of your solar generation, to avoid duplicating or including unwanted readings.

- **ge_cloud_automatic_evc** - Optional, defaults to false. When set to `true`, any GivEnergy EV charger on your account is wired into
Predbat's car planning, so **car_charging_energy**, **car_charging_planned** and **num_cars** need no `apps.yaml` entries of your own.
Chargers are taken in serial order, so charger N is car N, and this happens whether or not you have a GivEnergy battery.
Everything else about your car - **car_charging_battery_size**, **car_charging_limit** and **car_charging_soc** - still comes from
`apps.yaml` as usual.
This is a separate setting from **ge_cloud_automatic** because it registers a car and changes **num_cars**, so turning on inverter
auto-configuration does not silently change your car setup. The charger's own entities are published either way.
See [Components - GivEnergy Cloud Direct](components.md#ev-chargers-gecloud) for the entities this publishes.

- **ge_cloud_evc_control** - Optional, defaults to false. When set to `true`, Predbat starts and stops your GivEnergy EV charger from its
car charging plan, in the same way it can drive a myenergi Zappi or an Ohme charger. Charger N follows car N. Needs **ge_cloud_automatic_evc**,
since it is that setting which maps each charger to a car.
A `switch.predbat_gecloud_evc_control` entity appears when control is on, on by default, so you can hand the charger back without editing
`apps.yaml`; releasing sends a start command if Predbat had stopped the charger, so a car is never left unable to charge.
Read only mode releases the chargers in the same way.
See [Components - Charger control](components.md#charger-control-gecloud) for the details.

- **ge_cloud_inverter_control** - Optional, defaults to true. Set it to `false` to monitor your inverter through GE Cloud without
letting Predbat control it. Predbat still reads the inverters on your account and publishes their entities, but **ge_cloud_automatic**
is ignored (with a warning), so Predbat's inverter controls are not wired to GE Cloud, and Predbat writes no settings of its own: the
daily pass that sets the inverter's default options (SoC limits, power percentages, clearing charge and discharge slots 2 to 10) is
skipped. A change you make to one of the inverter's `_gecloud_` entities is still sent to the inverter.
The EV charger settings above are not affected.

- **ge_cloud_poll_settings** - Optional, defaults to false. GivEnergy limits how many API calls an account can make each day, and
reading the inverter's settings is done one register at a time, so Predbat reads them sparingly: the registers it controls at
startup and every 12 hours, and all the others only when it has no stored copy from the last 7 days. They are also re-read
straight away when Predbat leaves read only mode, and when a control failure shows the inverter is not doing what Predbat asked
(at most once every 4 hours, plus once more 30 minutes later if a slot is still failing). A setting you change in the GivEnergy app can therefore take up to 12 hours to be noticed. Set this
to `true` to read every register every 10 minutes instead, as older versions did, at the cost of many more API calls.

- **ge_cloud_status_poll_minutes** - Optional, defaults to 5. How often, in minutes, Predbat reads the inverter's live status
(SoC, battery, grid, load and solar power), its meter and the EV charger: one of 5, 10, 15 or 30, so that a reading is taken one
minute before every half-hour slot starts. GivEnergy gives each account a daily API allowance (see
[GivEnergy API allowance](components.md#givenergy-api-allowance-gecloud)) for personal API keys. **With a personal API key, set
this**: the default of 5 minutes (about 700 calls a day for one inverter) is about twice the paid allowance. Use 15 for a single
inverter (about 260-300 calls a day), or 30 (about 160-200) with **ge_cloud_data** (about 50 calls a day more), a GivEnergy EV
charger (three calls a poll, about 290 a day at 15 minutes), an EMS, more than one inverter, or other tools calling the
GivEnergy API with your key. A partner connection set up by Predbat.com does not use a personal key.

- **ge_cloud_evc_direct** - Optional, defaults to false. Set it to `true`, in place of **ge_cloud_direct**, when your inverter is
controlled by something else, such as GivTCP or the GivEnergy app, and you only want GE Cloud for your EV charger.
The inverters on your account are then never read, written to or reported; **ge_cloud_automatic_evc** and **ge_cloud_evc_control**
work as above. See [Components - Monitoring and control](components.md#monitoring-and-control-gecloud).

### SolaX Cloud Direct

Predbat supports direct communication with the SolaX Cloud API to control SolaX inverters and batteries without requiring local integrations.

#### Solax Cloud Setup

To use SolaX Cloud Direct, you need to obtain API credentials (client ID and client secret) from your SolaX Cloud account:

1. Log in to your SolaX Cloud account at:
   - EU: <https://www.solaxcloud.com>
   - US: <https://www.solaxcloud.us>
   - CN: <https://www.solaxcloud.com.cn>
2. Navigate to Settings → API Management (or Developer Settings)
3. Create a new API application or access existing credentials
4. Copy your **Client ID** and **Client Secret**
5. Add these to your `apps.yaml` configuration

If you set **solax_automatic** to `true`, Predbat will automatically discover your plants, inverters, and batteries, and configure all necessary entities without manual intervention.

```yaml
  solax_client_id: !secret solax_client_id
  solax_client_secret: !secret solax_client_secret
  solax_region: 'eu'  # Options: 'eu', 'us', or 'cn'
  solax_automatic: true
  solax_enable_controls: true
```

Keep `solax_client_id` and `solax_client_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

Set **solax_region** based on where your SolaX Cloud account is registered:

- `'eu'` - European region (default) - openapi-eu.solaxcloud.com
- `'us'` - United States region - openapi-us.solaxcloud.com
- `'cn'` - China region - openapi.solaxcloud.com

**solax_plant_id**: If you have multiple plants registered in your SolaX Cloud account but only want Predbat to control specific plants, you can restrict Predbat to only control specific plant IDs:

```yaml
  solax_plant_id: '1618699116555534337'
```

If not specified, Predbat will control all plants found in your account.

**solax_enable_controls**: Set to `false` to disable automatic inverter control (read-only mode). Useful for monitoring without control:

```yaml
  solax_enable_controls: false
```

When **solax_automatic** is set to `true`, Predbat will:

1. Discover all plants with inverters and batteries in your SolaX Cloud account
2. Give each plant an inverter slot of its own, with `inverter_type` `SolaxCloud`, after any inverters you configured by hand
   in `apps.yaml` (those keep their slots, and `num_inverters` counts both)
3. Create and configure all required entities including:
   - Battery power, SOC, capacity, and temperature sensors
   - Inverter and PV power sensors
   - Energy totals (yield, charged, discharged, imported, exported, load)
   - Charge/discharge schedule controls (start/end times, target SOC, rates)
   - Enable/disable switches for charge and export schedules
   - Reserve SOC setting

No manual entity configuration is required when using automatic mode. The configuration is done by Predbat's discovery
from what SolaX reports (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), so a plant that
appears later is configured without a restart. A hand-written `SolaxCloud` inverter whose entities name the plant id is
taken over, with a warning. Do not keep any other hand-written SolaX inverter (`SX4`, `SOLAX` or `SolaxCloud`) in
`apps.yaml` as well: it would be counted and controlled twice, and Predbat logs a warning naming that slot.
If no plant has both an inverter and a battery, SolaX reports an error and retries, waiting longer each time (up to about
two hours) until one does.

When SolaX Cloud is configured, Predbat creates the following entities for each plant ID:

**Sensors:**

- `sensor.predbat_solax_{plant_id}_battery_soc` - Battery state of charge (kWh)
- `sensor.predbat_solax_{plant_id}_battery_capacity` - Battery capacity (kWh)
- `sensor.predbat_solax_{plant_id}_battery_temperature` - Battery temperature (°C)
- `sensor.predbat_solax_{plant_id}_battery_max_power` - Battery maximum power (W)
- `sensor.predbat_solax_{plant_id}_inverter_max_power` - Inverter maximum power (W)
- `sensor.predbat_solax_{plant_id}_pv_capacity` - PV array capacity (kWp)
- `sensor.predbat_solax_{plant_id}_pv_power` - Current PV power (W), summed over the plant's inverters and used for **pv_power**
- `sensor.predbat_solax_{plant_id}_grid_power` - Current grid power (W), summed over the plant's inverters and used for **grid_power**
- `sensor.predbat_solax_{plant_id}_pv_yield` - Total PV generation (kWh), summed from the plant's inverters and used for **pv_today**. It reads 0 on a plant whose inverters have no PV inputs, such as a lone AC-coupled battery inverter; PV on a separate inverter that SolaX does not measure is not seen, so set **pv_today** from another source if you have one
- `sensor.predbat_solax_{plant_id}_total_yield` - Total yield as reported by SolaX for the plant (kWh); on a plant with an AC-coupled battery inverter this includes battery discharge
- `sensor.predbat_solax_{plant_id}_total_charged` - Total battery charged (kWh)
- `sensor.predbat_solax_{plant_id}_total_discharged` - Total battery discharged (kWh)
- `sensor.predbat_solax_{plant_id}_total_imported` - Total grid import (kWh)
- `sensor.predbat_solax_{plant_id}_total_exported` - Total grid export (kWh)
- `sensor.predbat_solax_{plant_id}_total_load` - Total load consumption (kWh, calculated)
- `sensor.predbat_solax_{plant_id}_total_earnings` - Total earnings from exports

**Control entities:**

- `number.predbat_solax_{plant_id}_setting_reserve` - Battery reserve SOC (%)
- `select.predbat_solax_{plant_id}_battery_schedule_charge_start_time` - Charge start time
- `select.predbat_solax_{plant_id}_battery_schedule_charge_end_time` - Charge end time
- `number.predbat_solax_{plant_id}_battery_schedule_charge_target_soc` - Charge target SOC (%)
- `number.predbat_solax_{plant_id}_battery_schedule_charge_rate` - Charge rate (W)
- `switch.predbat_solax_{plant_id}_battery_schedule_charge_enable` - Enable/disable charging
- `select.predbat_solax_{plant_id}_battery_schedule_export_start_time` - Export start time
- `select.predbat_solax_{plant_id}_battery_schedule_export_end_time` - Export end time
- `number.predbat_solax_{plant_id}_battery_schedule_export_target_soc` - Export target SOC (%)
- `number.predbat_solax_{plant_id}_battery_schedule_export_rate` - Export rate (W)
- `switch.predbat_solax_{plant_id}_battery_schedule_export_enable` - Enable/disable exporting

If you disable automatic configuration, you must manually configure inverter entities in `apps.yaml` similar to other inverter types. In this case, set:

```yaml
  solax_automatic: false
  num_inverters: 1
  inverter_type: 'SolaxCloud'
```

Then manually configure all required entities following the standard Predbat inverter configuration pattern.

#### Multi-inverter / Multi-plant setup

If you have multiple SolaX plants, automatic configuration will handle them automatically. Each plant will be treated as a separate inverter in Predbat's configuration, in the order SolaX lists them.

#### Supported inverter types (SolaX cloud)

SolaX Cloud API supports various SolaX inverter models including:

- X1 series (single-phase)
- X3 series (three-phase)
- X3-Hybrid series
- Other SolaX cloud-connected inverters

Both residential (business_type=1) and commercial (business_type=4) installations are supported.

#### Troubleshooting (SolaX cloud)

If you experience connection issues:

1. Verify your client ID and client secret are correct
2. Confirm you're using the correct region setting
3. Check that your SolaX Cloud account has API access enabled
4. Review Predbat logs for authentication errors
5. Test your API credentials using the standalone test:

```bash
cd /app_configs/6adb4f0d_predbat
python3 solax.py --client-id YOUR_CLIENT_ID --client-secret YOUR_CLIENT_SECRET --region eu
```

### Solis Cloud API

**EXPERIMENTAL:** This is a new integration and may have issues.

Predbat includes support for Solis inverters via the Solis Cloud API, allowing direct cloud-based monitoring and control of Solis hybrid inverters with battery storage.

#### Solis Cloud Configuration

Add the following to your `apps.yaml` to configure the Solis Cloud integration:

```yaml
  solis_api_key: !secret solis_api_key
  solis_api_secret: !secret solis_api_secret
  solis_automatic: true
  solis_control_enable: true
  solis_cloud_pv_load_ignore: false
```

Keep `solis_api_key` and `solis_api_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

**Configuration options:**

- `solis_api_key` - Your Solis Cloud API Key (KeyId) - obtain from Solis Cloud portal
- `solis_api_secret` - Your Solis Cloud API Secret (KeySecret) - obtain from Solis Cloud portal
- `solis_inverter_sn` - Default is all inverters on your account unless set. Can be a single string or a list for multiple inverters.
- `solis_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `solis_base_url` - Solis Cloud API base URL (optional, auto-detects region)
- `solis_control_enable` - Enable/disable control commands (default: `true`, set to `false` for monitoring only)
- `solis_cloud_pv_load_ignore` - Optional, defaults to false. When set to `true`, Predbat will override the **solis_automatic** setting and use the **load_today**, **load_power**, **pv_today** and **pv_power** sensors configured in `apps.yaml`.<BR>
This can be useful if the Solis cloud data in the does not accurately reflect your house PV and load (e.g. multiple inverters that share load or PV inverter and micro-inverters) and you want to use a custom sensors.  All other sensors will use either the `apps.yaml` entries or the Solis Cloud entities depending upon **solis_automatic**.
- `solis_nominal_voltage` - Optional, your battery's nominal pack voltage (e.g. cell count x nominal cell voltage per cell - **not** the live/resting battery voltage reported by the inverter, which varies with charge state). The inverter stores its charge and discharge limits as currents, so this is the voltage Predbat uses to convert them to watts: it sets the `battery_capacity` sensor, the max charge/discharge power and slot power sensors, and hence `battery_rate_max`. Without it, Predbat infers the voltage instead: on an LV pack it classifies the pack from the BMS-requested charge voltage the inverter reports (48V below 55V, 51.2V at or above it), and on an HV pack it continues to use the live reading. The LV result is fixed across polls, so nothing drifts as the battery charges and discharges, but it is an inference rather than a stated figure, so `battery_capacity` is flagged unreliable (a `reliable: false` attribute, plus a log warning). Set this option for an accurate figure - and note that on an HV pack it is the only way to stop the derived watt values moving with state of charge. `soc_max` must still be set manually either way (see below), the `battery_capacity` sensor is informational only and is not auto-bound to it.
- `solis_parallel_slaves` - Optional, for inverters wired in parallel (master and slave) on one battery bank. Maps each master's serial number to its slave's serial number, or a list of them; quote serial numbers that are all digits. On such a pair the master's charge and discharge slot current is the whole group's, shared between the inverters, so when Predbat sets the master's slots it adds each slave's planned current for the same slot to the master's own. Every slave must also be one of the inverters Predbat controls (see `solis_inverter_sn`), and the shared slot current only applies in TOU V2 mode (inverters with six charge and discharge slots).<BR>
With `solis_automatic`, both inverters of a pair report the shared battery, so counting both would add the slave's partial battery power on top of the master's (which is already the whole group's) and count the bank's size and charge twice. Predbat therefore configures the **master alone** for the group: the slave is left out of every battery, grid, load, import/export and control setting and is never written to, and the master is planned at the group's slot current and sized with the group's combined inverter power. The slave's PV still counts towards the PV totals, and a slave with no battery of its own is not folded or added to the group's power. Set `soc_max` to the **whole shared bank** (one value, on the master). A slave whose master is not one of the inverters, or has no battery Predbat configures, keeps its own battery, and this is logged as a warning. In a hand-written `apps.yaml` (without `solis_automatic`) nothing is left out for you and each inverter you list is planned at its own rate.
- `solis_parallel_slot_current_max` - Optional, used with `solis_parallel_slaves`: the most, in amps, that the master's slot current may be set to for the whole group. Without it the master's slots stay capped at its own battery limit (CID 7224/7226), however many inverters share them, and without `solis_parallel_slaves` it does nothing. Set it from your **battery bank's** rated maximum continuous charge and discharge current, never from the sum of the inverters' ratings: two inverters can draw more than a shared bank can safely take. Predbat also checks the slot accepts it by probing, as it does for every inverter's slot current, and uses the lower figure.

```yaml
  solis_parallel_slaves:
    "MASTER_SERIAL": "SLAVE_SERIAL"
  solis_parallel_slot_current_max: 270
```

#### Important notes (Solis)

**IMPORTANT:** The Solis Cloud integration cannot automatically determine your battery size from the inverter. You have two options:

1. **Manual configuration (recommended):** Set `soc_max` in `apps.yaml` manually to your battery capacity in kWh:

```yaml
  soc_max:
    - 13.5
```

Replace `13.5` with your actual battery capacity in kWh.

2. **Automatic detection:** Leave `soc_max` unset or set to 0, and Predbat will attempt to automatically determine battery size by analyzing historical charging data. This requires:
   - At least several days of historical data from `soc_percent` and `battery_power` sensors
   - Charging periods with at least 15% SoC change
   - May take time to collect sufficient data

Manual configuration is recommended as it's immediate and more reliable.

#### Automatic configuration (solis_automatic: true)

When `automatic: true` (recommended), Predbat will automatically create and configure the following entities for each inverter:

**Sensors:**

- Battery SOC, capacity, voltage, current, power, and temperature
- PV power and total energy
- Grid power and import/export energy
- Load power and consumption
- Inverter status and product model

**Control entities:**

- Reserve SOC setting
- Charge/discharge slot times (6 slots supported)
- Charge/discharge target SOC per slot
- Charge/discharge power rates
- Charge/discharge enable switches per slot
- Storage mode selection
- Battery protection settings

No manual entity configuration is required when using automatic mode.

Automatic mode plans each direction at the most a charge or discharge slot can actually be set to. Some inverters refuse slot currents well below the maximum current they report, with no way to read the real limit. For example, a 3.6kW inverter reports 100A but only accepts 60A. So when Predbat first sees an inverter, it measures the ceiling itself. It writes test currents to one of slots 2-6 that is not in use: first the inverter's reported maximum charge or discharge current, then lower values until one is accepted. It then puts back the value that slot held. It saves the result, and checks it again at most once a day, starting from the saved value. Until an inverter has been measured, the current it can deliver at its rated power is used as an estimate. Once measured, the measured ceiling replaces that estimate, so a hybrid that can charge from PV above its AC rating is not held back. Predbat only uses slot 1 itself, so the test does not touch the schedule. The results are published as `sensor.predbat_solis_<serial>_slot_charge_power_max` and `..._slot_discharge_power_max`, and used for `inverter_limit_charge` and `inverter_limit_discharge`. `battery_rate_max` is set to the larger of the two, so a battery allowed to discharge faster than it charges is planned at both rates. An `inverter_limit_charge` or `inverter_limit_discharge` you set in `apps.yaml` takes precedence - use it to state a lower limit such as your inverter's AC rating.

#### Manual configuration (solis_automatic: false)

If you disable automatic configuration, you must manually configure inverter entities in `apps.yaml` similar to other inverter types. In this case, set:

```yaml
  solis_api_key: !secret solis_api_key
  solis_api_secret: !secret solis_api_secret
  solis_automatic: false
  solis_control_enable: true
  num_inverters: 1
  inverter_type: 'SolisCloud'
  soc_max:
    - 13.5
```

Then manually configure all required entities following the standard Predbat inverter configuration pattern.

#### Supported inverter types (Solis Cloud)

The Solis Cloud API supports various Solis hybrid inverter models with battery storage, including:

- RHI series (single-phase hybrid)
- RAI series (AC-coupled retrofit storage inverter)
- S5 series hybrid inverters
- Other Solis cloud-connected hybrid inverters

Both V1 (older firmware) and V2 (newer firmware) time window formats are automatically detected and supported.

#### Troubleshooting (Solis Cloud)

If you experience connection issues:

1. Verify your API key and secret are correct
2. Check your inverter serial number is exact (no spaces or extra characters)
3. Confirm your Solis Cloud account has API access enabled
4. Review Predbat logs for authentication errors
5. Ensure `soc_max` is set correctly in `apps.yaml` (battery capacity in kWh)
6. Check that `control_enable` is set appropriately for your needs

### DEYE Cloud API

**EXPERIMENTAL:** This is a new integration and may have issues.

Predbat includes support for DEYE (Sunsynk-family) hybrid inverters via the DeyeCloud OpenAPI, providing direct cloud-based monitoring and battery control - no local Modbus/RS485 access is required.

#### DEYE Cloud Configuration

Create a developer app at [developer.deyecloud.com](https://developer.deyecloud.com) to obtain an App ID and App Secret, then add the following to your `apps.yaml`:

```yaml
  deye_app_id: !secret deye_app_id
  deye_app_secret: !secret deye_app_secret
  deye_username: !secret deye_username
  deye_password: !secret deye_password
  deye_data_center: 'eu'
  deye_automatic: True
```

Keep `deye_app_id`, `deye_app_secret`, `deye_username` and `deye_password` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

**Configuration options:**

- `deye_app_id` - Your DeyeCloud developer app's App ID (obtained from developer.deyecloud.com)
- `deye_app_secret` - Your DeyeCloud developer app's App Secret
- `deye_username` - Your DeyeCloud account e-mail address or username
- `deye_password` - Your DeyeCloud account password
- `deye_data_center` - The DeyeCloud region your account is registered in: `'eu'` (default), `'am'` or `'india'`
- `deye_company_id` - Optional, only needed for installer/business accounts
- `deye_inverter_sn` - Optional, restrict Predbat to specific inverter serial number(s) - a single string or a list. Default is all battery inverters found on the account
- `deye_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `deye_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent DEYE Cloud from overwriting the `pv_power` config
- `deye_battery_nominal_voltage` - Optional, your battery's nominal voltage in volts (for example `51.2` for a typical 16-cell LiFePO4 pack). Predbat multiplies the Ah and amp figures DEYE Cloud reports by this voltage to work out the battery size and maximum charge rate.
  Normally Predbat works out the voltage from the charge voltage the battery reports, assuming LiFePO4 cells; set it if your battery uses a different chemistry, or if the log warns that kWh cannot be derived and asks you to set `deye_battery_nominal_voltage` (or set `soc_max` instead).

`deye_auth_method` defaults to `'app_credentials'` so the self-hosted add-on manages its own DeyeCloud token from the credentials above. On Predbat.com the token is injected and refreshed by the platform instead (`deye_auth_method: 'oauth'`) - self-hosted users should leave this at the default.

When **deye_automatic** is set to `true`, Predbat will discover every battery inverter registered against your DeyeCloud account and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [Components - DEYE Cloud API](components.md#deye-cloud-api-deye) for full details.

### Sunsynk Cloud API

**EXPERIMENTAL:** Nobody on the Predbat project has a Sunsynk account, so this integration's wire format is inferred from third-party open-source clients rather than documented, and every request/response is traced to the log by default so a tester can capture evidence for an issue report.

Predbat includes support for Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing direct cloud-based monitoring and, once confirmed against your own hardware, battery control - no local Modbus/RS485 access is required.

#### Sunsynk Cloud Configuration

Add your Sunsynk Connect account e-mail and password (the same login used by the Sunsynk phone app) to your `apps.yaml`:

```yaml
  sunsynk_username: !secret sunsynk_username
  sunsynk_password: !secret sunsynk_password
  sunsynk_region: 'sunsynk'
  sunsynk_automatic: true
  sunsynk_control_enable: true
```

Keep your Sunsynk login in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

**Configuration options:**

- `sunsynk_username` - Your Sunsynk Connect account e-mail address
- `sunsynk_password` - Your Sunsynk Connect account password
- `sunsynk_region` - The API region your account is registered in: `'sunsynk'` (default, `api.sunsynk.net`) or `'inteless'` (`pv.inteless.com`)
- `sunsynk_auth_method` - The login flow: `'password'` (default, RSA-encrypted login), `'password_legacy'` (the pre-2025 plaintext login, opt-in for regions that still serve it) or `'oauth'` (Predbat.com injects and refreshes the token)
- `sunsynk_inverter_sn` - Optional, restrict Predbat to specific inverter serial number(s) - a single string or a list. Default is all inverters found on the account. For parallel inverters sharing one battery, list the master only - its slaves are included automatically and the group is controlled as one inverter
- `sunsynk_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `sunsynk_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent Sunsynk Cloud from overwriting the `pv_power` config
- `sunsynk_control_enable` - Allow Predbat to write charge/export schedules to the inverter (default: `true`, set to `false` for monitoring only)
- `sunsynk_battery_nominal_voltage` - Optional override for the battery pack's nominal voltage, only needed if it cannot be inferred from the reported charge target

`sunsynk_auth_method: 'password'` never automatically falls back to `'password_legacy'` - if the RSA login fails, retry with `password_legacy` deliberately rather than have Predbat silently send your password in plaintext. `password_legacy` is still sent over TLS, but without the additional RSA encryption layer, so only choose it for a region whose API still serves the older login.

Settings changes reach the inverter via the dongle's next poll, typically one to five minutes after Predbat writes them. Using the Sunsynk phone app while Predbat is running can overwrite Predbat's settings, and vice versa - there is a single whole-object write endpoint, so the last writer wins.

When **sunsynk_automatic** is set to `true`, Predbat will discover every inverter registered against your Sunsynk Connect account and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [Components - Sunsynk Cloud API](components.md#sunsynk-cloud-api-sunsynk) for full details, and [Sunsynk Cloud setup](inverter-setup.md#sunsynk-cloud) for the diagnostics CLI walkthrough.

### AlphaESS Cloud API

**EXPERIMENTAL:** Nobody on the Predbat project has AlphaESS hardware, so this integration's wire behaviour is inferred from AlphaESS's published Open API documentation and from the Home Assistant AlphaESS integration, rather than confirmed against real inverters. Every request and response is traced to the log by default, so a tester's log is usable evidence for an issue report - please open one if anything here doesn't match what you see.

Predbat includes support for AlphaESS hybrid inverters via the AlphaESS Open API, providing direct cloud-based monitoring and timed charge control - no local Modbus/RS485 access is required. It **cannot** control export, see below.

#### AlphaESS cannot be used to control export

**The AlphaESS Open API has no way to export your battery to the grid, so Predbat cannot make it do so.** This is a limitation of the API rather than of Predbat - see [issue #4701](https://github.com/springfall2008/batpred/issues/4701) for the field report and the evidence behind this section.

The only battery controls the API offers are a grid-charge window with a target SoC (`updateChargeConfigInfo`) and a discharge window with an SoC floor (`updateDisChargeConfigInfo`), or both together on entitled systems (`setTimeChargeBySn`). There is no forced-export, working-mode or dispatch endpoint of any kind. In practice that means:

- **Force Export does nothing.** AlphaESS's own documentation describes the discharge window as a *permission* window rather than a forced export: during the window the system runs in self-consumption mode, and outside it the battery is only allowed to charge. A programmed export window therefore has the battery cover house load and export nothing beyond genuine solar surplus, which is exactly what testers see.
- **Freeze Export does nothing either.** Predbat implements Freeze Export by disabling charging while leaving the inverter in Demand mode, so that solar surplus reaches the grid instead of the battery. The API has no way to stop the battery charging from solar - `gridCharge` gates only *timed grid charging*, and with it off the system reverts to self-consumption, where surplus solar charges the battery as usual. The settings Predbat writes for Freeze Export come out identical to the ones it writes for Demand mode.

**So set `select.predbat_mode` to `Control charge` on an AlphaESS system.** Predbat then plans and writes no export windows at all, and the plan contains only what the inverter can actually deliver: charging from the grid at cheap rates, and covering house load the rest of the time. Left in `Control charge & discharge`, Predbat builds a plan around exports that never happen, and it also programs the discharge window up to `plan_interval_minutes` ahead of each planned export slot - which, on the permission-window semantics above, bars the battery from covering house load until that window opens, so a load spike is met from the grid instead. That side effect has been reported separately, on leaving an Axle VPP event, in [issue #4723](https://github.com/springfall2008/batpred/issues/4723).

Forced export *is* achievable on AlphaESS hardware over **local Modbus**, whose dispatch registers offer forced discharge, forced export and a solar-export-priority mode. None of that is reachable from the cloud API. If controlled export matters to you, a local Modbus integration feeding Predbat's standard inverter entities is the route to it, and the AlphaESS Cloud component is still useful for monitoring alongside.

#### AlphaESS Cloud Configuration

Register a developer application at [open.alphaess.com](https://open.alphaess.com/) to obtain an AppID and AppSecret, then add them to your `apps.yaml`:

```yaml
  alphaess_app_id: !secret alphaess_app_id
  alphaess_app_secret: !secret alphaess_app_secret
  alphaess_automatic: true
  alphaess_control_enable: true
```

Keep `alphaess_app_id` and `alphaess_app_secret` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

**Configuration options:**

- `alphaess_app_id` - Your AlphaESS developer AppID, from <https://open.alphaess.com/>
- `alphaess_app_secret` - Your AlphaESS developer AppSecret
- `alphaess_inverter_sn` - Optional, restrict Predbat to specific system serial number(s) - a single string or a list. Default is every battery system found on the account
- `alphaess_automatic` - Set to `true` to automatically configure Predbat entities (recommended, default: `false`)
- `alphaess_automatic_ignore_pv` - Optional, defaults to `false`. When `automatic` is enabled, set to `true` to prevent AlphaESS Cloud from overwriting the `pv_power` config
- `alphaess_control_enable` - Allow Predbat to write charge/export schedules to the inverter. Defaults to **`true`** - an AlphaESS component that is configured but not writing to the inverter is not what most users expect, so set this to `false` explicitly if you only want monitoring
- `alphaess_battery_rate_max` - Optional override, in Watts, for the battery's maximum charge/discharge rate - see below
- `alphaess_api_delay` - Optional pacing between API calls, in seconds (default: `2`). AlphaESS advise a minimum 10-second polling interval between calls to the same endpoint
- `alphaess_min_write_interval` - Optional minimum spacing between writes to the same inverter, in seconds (default: `300`). Both write endpoints are documented as writable once per 24 hours, so this is the first line of defence against exhausting that budget. Predbat applies a schedule in stages (window, then enable, then target SoC), so for up to 60 seconds after a write it will still send a small number of corrections to the schedule it just sent - otherwise a half-applied schedule, such as a charge window carrying the previous cycle's target SoC, would sit on the inverter for the whole interval

Regardless of `alphaess_control_enable`, `switch.predbat_set_read_only` holds back Predbat's own automatic writes - **including Predbat's periodic re-apply** of a schedule it already believes is correct, not just new plan changes. It does **not** hold back a manual press of a schedule write button in Home Assistant - that matches Sunsynk's behaviour. A press is not forced, though: it applies the schedule through the same path Predbat's own cycle uses, so it sends nothing if the payload is unchanged since the last successful write, and is held until the next eligible cycle if it falls inside `alphaess_min_write_interval`. A press can therefore reach the inverter, but is not guaranteed to. If you want to be completely sure nothing is written, avoid pressing a write button while read-only is set, as well as checking the switch.

An AlphaESS-connected EV charger is detected automatically.** `getLastPowerData` reports its per-charger power as `null` when no charger is fitted, which is the one documented signal that one physically exists. For a system that has one, Predbat publishes `ev_power` (W) and `ev_energy_today` (kWh) and, when `automatic` is enabled, points `car_charging_energy` at the charger energy of every system that has one. That mapping is inert on its own - Predbat only subtracts car energy from house load once `car_charging_hold` is enabled. Systems with no charger are left out, because their EV energy reads a permanent zero that is indistinguishable from a charger nobody uses. Controlling the charger is not supported

Settings changes do not reach the inverter immediately: they land on the AlphaESS cloud straight away, but the inverter only picks them up on its next poll of the cloud, typically one to five minutes after Predbat writes them. Reading the settings back immediately after a write showing the old values is expected during that window, not a failure.

AlphaESS's charge and discharge endpoints are whole-object replacements, and there is no locking between callers. Using the AlphaESS phone app while Predbat is running can overwrite Predbat's settings, and using Predbat can equally overwrite a change you just made in the app - the last writer wins either way.

Charge and discharge windows are snapped to the API's 15-minute grid (`:00`, `:15`, `:30`, `:45`) before being written. This is because off-grid values are accepted by the API without an error but then silently ignored by the device, which would otherwise look like a working configuration that quietly does nothing.

Charge/discharge rate handling differs by system entitlement. Systems entitled to AlphaESS's periodic schedule API get a genuine power setpoint alongside up to six windows; systems that are not fall back to the older two-window endpoints, which have no rate field at all, so a **non-zero** rate you configure is simply not honoured there - only the window times and the enable flag reach the inverter. A **zero** rate is meaningful on both paths, however, because there is no separate pause endpoint - Predbat signals a hold by writing a window with a zero rate, and both the legacy and periodic paths turn that into a held window (discharge time control on, with no permitted period) rather than an open one. That holds the battery out of *discharging*; nothing in the API can stop it charging from solar, which is why Freeze Export is not deliverable - see [AlphaESS cannot be used to control export](#alphaess-cannot-be-used-to-control-export).

`battery_rate_max` is not reported by the API at all, so Predbat estimates it from the inverter's nominal AC power (`poinv`) rather than leave it unset - an unset value would silently fall back to a generic 2600W internal default instead. On a well-matched AlphaESS package `poinv` is close to the real battery rate, but where it isn't, correct it either with `battery_rate_max_scaling` (Predbat will suggest a value in the log once it has measured your actual achieved rate) or by setting `alphaess_battery_rate_max` directly to your pack's real limit in Watts.

The API does not report a grid export limit either, and Predbat defaults `export_limit` to 99999W in its absence. If your site's grid connection is capped below the inverter's rating (a G98/G99 limitation notice), you **must** set `export_limit` by hand in `apps.yaml` - otherwise Predbat will plan exports your connection cannot actually deliver.

With `alphaess_automatic` on, discovery sets `switch.predbat_inverter_hybrid` from what each system reports (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A system is reported as AC-coupled (switch off) only on agreeing evidence - no DC PV strings reported alongside PV energy with no PV nameplate rating - and as a hybrid (switch on) when it reports DC PV strings. Until either has been seen it reports neither, since most AlphaESS units are DC-coupled hybrids; once decided, the answer is kept (across restarts too) rather than dropped each night or on a reading that leaves the strings out. If you have retrofitted an AC-coupled AlphaESS battery onto an existing PV system, check this switch by hand rather than relying on automatic detection.

AlphaESS also sells plug-in solar products with no battery (the VT1000 family, for example). Systems that report no battery capacity are skipped by design during discovery - there is nothing for Predbat to control on them, and they will not appear as an inverter.

Not every system serves live power data (`getLastPowerData`). If a system doesn't, Predbat automatically falls back to five-minute history data (`getOneDayPowerBySn`) instead, so it keeps working with slightly coarser timing. It's re-probed for live data on every config refresh, so it moves back to live data by itself if the system starts serving it again - no configuration change is needed either way.

Unbinding a system (available via a per-serial `switch.predbat_alphaess_<serial>_unbind` entity) is **one-way** from Home Assistant: Predbat can ask AlphaESS to unbind a system, but it cannot bind one back. Re-binding needs a verification code emailed to the system's registered owner, and has to be done outside Predbat - either with the standalone CLI (`python3 alphaess.py --verify` to request the emailed code, then `python3 alphaess.py --bind` once you have it) or via the AlphaESS portal.

When **alphaess_automatic** is set to `true`, Predbat will discover every battery system registered against your AppID and automatically create and configure all required sensors and schedule control entities for each one - no manual entity configuration is required.

See [AlphaESS Cloud setup](inverter-setup.md#alphaess-cloud) for the diagnostics CLI walkthrough.

### Growatt Cloud OpenAPI

Predbat.com completes Growatt's OAuth flow and injects the short-lived access token, its expiry, the refresh handle, regional API base and the customer's selected inverter serial. The normal SaaS configuration is therefore generated for the instance rather than copied into a user's `apps.yaml`:

```yaml
  growatt_key: !secret growatt_key
  growatt_auth_method: oauth
  growatt_token_expires_at: '2026-10-20T23:00:00Z'
  growatt_token_hash: !secret growatt_token_hash
  growatt_inverter_sn: SPH123456
  growatt_base_url: https://opencloud.growatt.com/prod-api
  growatt_automatic: true
  growatt_control_enable: true
```

The token and token hash are credentials and must stay in `secrets.yaml` on a self-hosted installation. A raw access token without the Predbat.com refresh route will stop working when it expires.

Configuration keys:

- `growatt_key`, `growatt_token_expires_at`, `growatt_token_hash` and `growatt_auth_method`: the OAuth state supplied by Predbat.com
- `growatt_inverter_sn`: one serial or a list of serials authorised for this token
- `growatt_base_url`: the OpenAPI base URL for the Growatt application registration, default `https://opencloud.growatt.com/prod-api`. It must include the `/prod-api` path, not just the host, because the endpoint paths (such as `/oauth2/getDeviceInfo`) are appended to it. A trailing slash is ignored
- `growatt_automatic`: automatically bind all monitoring and schedule entities (recommended)
- `growatt_automatic_ignore_pv`: preserve a manually configured `pv_power` and `pv_today` source
- `growatt_control_enable`: allow dispatch writes, default `true`; set false for monitoring only
- `growatt_battery_rate_max`: optional W override when the reported battery rating is wrong or absent
- `growatt_api_delay`: delay between different-device calls, default `0.2` seconds
- `growatt_min_write_interval`: dispatch pacing, default and minimum `6` seconds (Growatt's five-second limit plus a second of margin)

Growatt's public time-slot dispatch has no SoC field. Predbat still exposes its usual charge target and export floor entities, but enforces them from telemetry, which Growatt updates about every five minutes. When the charge target is reached the charge slot stays in place at 0% power, so the battery holds until the window ends (full power resumes if the charge level falls more than 1% below the target); when the export floor is reached the export command is stopped. The local inverter `dischargeCutOffSOC` is also included in the discharge floor. Expect up to one telemetry interval (about five minutes) of overshoot and confirm the behaviour on the target model before relying on it.

Growatt has no reserve Predbat can hold the battery with, so the reserve functions (`switch.predbat_set_reserve_enable` and the reserve-based holds) are turned off for this inverter. Outside a slot the inverter runs its own self-consumption down to its local minimum.

The slot table Predbat last wrote is saved across restarts, and the table the device actually holds is read back every 10 minutes into `sensor.predbat_growatt_<serial>_dispatch_slots` (UTC times, in its `slots` attribute). When **switch.predbat_set_read_only** is turned on, or `growatt_control_enable` is false, Predbat clears the slot table it wrote, handing control back to the inverter's own settings. The slot table only carries the charge window. An export is sent as Growatt's timed discharge command (`duration_and_power_charge_discharge`, `dischargeCommand` at the planned power), because an export time slot on a live SPH only let surplus out, while the timed command exported the battery at full power. The command runs for 10 minutes at a time and is renewed while the export window lasts, so if Predbat stops running the inverter stops exporting by itself within 10 minutes. It is stopped (`selfConsumptionCommand`) when the window ends early, and on read-only or `growatt_control_enable: false`, as it keeps running even after `enable_control` is turned off. Before the first export command, Predbat disables the inverter's OpenAPI export limit if it reads as enabled (see below).

The API times are UTC. Predbat converts the local planned windows on every apply, including the current daylight-saving offset, and splits a window that crosses UTC midnight.

Predbat reads the inverter's OpenAPI export limit (`readDeviceDispatch` `export_limit`) every eight hours. Growatt gives it as a percentage; Predbat takes that as a percentage of the inverter's rated output (`nominalPower`). On a live SPH, while the limit was enabled - at 0%, and again at 100% - no OpenAPI command exported the battery; once it was disabled the timed discharge command exported at full power. So, while it is in control, Predbat disables the limit before an export unless it already reads as disabled (reading it first if it has not been read yet), and leaves it disabled - it is not set back on release. Predbat does not change it while it is read-only. If the limit still reads as enabled after three attempts to disable it, Predbat takes it as locked (by your installer, say): it stops trying, logs a warning, and plans exports within it. A limit that only could not be read back is never taken as locked. The lock is saved across restarts and cleared when a later read finds the setting changed, so changing it in the Growatt app makes Predbat try again.

`export_limit` is bound to `sensor.predbat_growatt_<serial>_export_limit`, the limit Predbat plans with, in W: 99999 (no limit) while the inverter's limit is disabled, unknown, or about to be disabled before an export; the inverter's own limit once it is locked, or while Predbat is read-only or not in control, as nothing will change it then. The inverter's own setting is in the sensor's `enabled`, `percentage`, `device_limit_w` and `locked` attributes. If your grid connection is capped below the inverter's rating, set `export_limit` in `apps.yaml`: your value is kept rather than replaced.

The inverter's own SoC floors from the device information are published as `sensor.predbat_growatt_<serial>_discharge_cutoff_soc` (`dischargeCutOffSOC`) and `sensor.predbat_growatt_<serial>_backup_cutoff_soc` (`backupCutOffSOC`, the off-grid minimum). The discharge cut-off acts as the floor for forced export, not as a reserve. Predbat's export commands stop at it, so at 100% Predbat's exports do nothing. Neither value is used as Predbat's minimum reserve, and the OpenAPI cannot change either, so set them in the Growatt app.

See [Components - Growatt OpenAPI](components.md#growatt-openapi-growatt) and [Growatt Cloud setup](inverter-setup.md#growatt-cloud-openapi).

### Fox Cloud API

Predbat can talk to Fox ESS inverters directly through the Fox Cloud API, configured with `fox_key` and the other `fox_` settings in `apps.yaml`.
These include `fox_poll_seconds`, which sets how often the live data such as battery SoC is fetched (default `300`).
See [Components - Fox ESS API](components.md#fox-ess-api-fox) for the full list of settings and what each one does.

### num_inverters

The number of inverters you have. If you increase this above 1 you must provide multiple of each of the inverter entities

It can be left out when a component configures your inverters automatically, such as [givtcp_rest](#rest-interface-inverter-control) or **ge_cloud_automatic**: it is then set for you.

```yaml
  num_inverters: 1
```

### inverter_type

inverter_type must be set to one of the inverter types that are already pre-programmed into Predbat (or to your own custom type).
It has no default: it may be left out only when a component configures the inverter automatically (any `*_automatic` option, such as `ge_cloud_automatic`, or `givtcp_automatic`, which is on by default with `givtcp_rest`). With `givtcp_automatic: false` you configure the inverter yourself, `inverter_type` included.
Otherwise Predbat stops with the error `inverter_type is not set in apps.yaml`.

The pre-programmed types are:

- `AlphaESSCloud` - AlphaESS Cloud integration
- `DeyeCloud` - DEYE Cloud API integration (EXPERIMENTAL)
- `DUMMY` - Dummy (simulated) inverter, for testing
- `EnphaseCloud` - Enphase Cloud integration (EXPERIMENTAL)
- `FoxCloud` - Fox Cloud integration
- `FoxESS` - FoxESS via modbus
- `GE` - GivEnergy via GivTCP
- `GEC` - GivEnergy Cloud integration
- `GEE` - GivEnergy EMC
- `GrowattCloud` - Growatt public OpenAPI integration (EXPERIMENTAL)
- `GS` - Ginlong Solis
- `GS_fb00` - Ginlong Solis (FB00)
- `GWMQTT` - Predbat Gateway (ESP32 Gateway over MQTT)
- `HanchuCloud` - Hanchu ESS Cloud integration
- `HU` - Huawei Solar
- `SA` - Solar Assistant
- `SE` - SolarEdge
- `SF` - Sofar HYD
- `SFMB` - Sofar HYD with solarman modbus
- `SIG` - SigEnergy Sigenstor
- `SIGCLOUD` - Sigenergy Cloud integration
- `SK` - Sunsynk
- `SolaxCloud` - SolaX Cloud API integration (EXPERIMENTAL)
- `SolisCloud` - Solis Cloud API integration (EXPERIMENTAL)
- `SunsynkCloud` - Sunsynk Cloud integration
- `SX4` - Solax Gen4 (Modbus Power Control)
- `TESLA` - Tesla Powerwall (via Teslemetry)

If you have multiple inverters, then set inverter_type to a list of the inverter types.

If you have created a [custom inverter type](inverter-setup.md#i-want-to-add-an-unsupported-inverter-to-predbat) in `apps.yaml` then inverter_type **must** be set to the same code as has been used in the custom inverter definition.

### inverter_hybrid_override

`inverter_hybrid_override` sets **switch.predbat_inverter_hybrid** from `apps.yaml`, above what discovery reads from your inverters
(see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). Without it, an inverter component with automatic configuration
on sets the switch from what the inverter reports, and a value you set by hand is put back on the next changed report (including after
every restart). It has two forms:

- **A single value** holds the switch at that value whatever the inverters report. Predbat writes it whenever the switch differs - at
  startup and on any changed report - and logs `Coordinator: inverter_hybrid set on - inverter_hybrid_override in apps.yaml` (or `off`):

```yaml
  inverter_hybrid_override: False   # AC coupled, whatever the inverters say
```

- **A list, one entry per inverter**, in the same order as `inverter_type`. A `True` or `False` entry replaces what discovery reports
  for that inverter, or, for an inverter you configured by hand in `apps.yaml`, gives it a say it would not otherwise have. A `null` (or
  `None`, or a missing) entry leaves that inverter to what it reports. The entries then go through the usual rule: any inverter not hybrid turns the
  switch off, otherwise any hybrid turns it on, otherwise it is left as it is:

```yaml
  inverter_hybrid_override:
    - True    # inverter 0 is a hybrid, whatever it reports
    - null    # inverter 1: as discovery reports it
```

The list follows Predbat's inverter slots, which discovery assigns only for components that hand their inverters to it (GE Cloud
with `ge_cloud_automatic`); an inverter from another component that configures itself is not matched to an entry, so for those use
the single value. A value that is not `True`, `False` (or `on`/`off`, `yes`/`no`), or a list of them and `null`, is ignored with a warning.
Teslemetry's own `teslemetry_hybrid` still sets what Teslemetry reports; `inverter_hybrid_override` sits above it.

### geserial

geserial is only needed when you point `apps.yaml` at GivTCP's own Home Assistant entities yourself - without [givtcp_rest](#rest-interface-inverter-control),
or with `givtcp_automatic: false`. With `givtcp_rest` and `givtcp_automatic` on (the default) Predbat configures your inverters from GivTCP's REST API,
so the GivTCP template does not set it.

Only for GE inverters, this is a helper regular expression to find your inverter serial number, if it doesn't work edit it manually or change individual entities to match.

If you  have more than one GivEnergy inverter you will need one per inverter to be used in the later configuration lines.  If you only have a single GivEnergy inverter then comment out all lines that refer to geserial2 in `apps.yaml`.

```yaml
  geserial: 're:sensor.givtcp_(.+)_soc_kwh'
  geserial2: 're:sensor.givtcp2_(.+)_soc_kwh'
```

If you are running GivTCP v3 and have an 'All-In-One' (AIO) or a 3-phase inverter then the helper regular expression will not correctly work
and you will need to manually set geserial in `apps.yaml` to your inverter serial number which must be entered in lower case, e.g.:

```yaml
  geserial: 'chNNNNgZZZ'
```

*TIP:* If you have a single GivEnergy AIO, all control is directly to the AIO and the gateway is not required.<BR>
Check the GivTCP configuration to determine whether inverter 1 (the 'givtcp' sensors) is the AIO or the gateway, or inverter 2 (the 'givtcp2' sensors) is the AIO or gateway.<BR>
Then in `apps.yaml` comment out the lines corresponding to the gateway, leaving just the givtcp or givtcp2 lines for the AIO.
Also, delete the [appropriate givtcp_rest inverter control line](#rest-interface-inverter-control) corresponding to the gateway so that Predbat controls the AIO directly.

*TIP2:* If you have multiple GivEnergy AIO's, all the AIO's are controlled by the AIO gateway and not controlled individually.<BR>
geserial should be manually configured to be your AIO gateway serial number 'gwNNNNgZZZ' and all the geserial2 lines should be commented out in `apps.yaml`.
You should also delete the [second givtcp_rest inverter control line](#rest-interface-inverter-control) so that Predbat controls the AIOs via the gateway.

With [`givtcp_automatic`](#rest-interface-inverter-control) on (the default) Predbat does both of these for you: an AIO behind a gateway
that fronts several AIOs is left to the gateway, and a gateway in front of a single AIO is left out in favour of the AIO's own endpoint.

GivTCP version 3 is required for multiple AIOs or a 3-phase inverter, but it should be noted that GivTCP there are still compatibility issues between GivTCP and the 3-phase inverters.

## Historical data

Predbat can either get historical data (house load, import, export and PV generation) directly from GivTCP or it can obtain it from the GivEnergy cloud.
Unless you have a specific reason to not use the GivTCP data (e.g. you've lost your GivTCP data), its recommended to use GivTCP.

### Data from Home Assistant

If a component configures your inverter automatically, such as [givtcp_rest](#rest-interface-inverter-control) or [ge_cloud_automatic](#givenergy-cloud-direct), these entries are set for you;
those sections say when a value of your own is used instead. Otherwise the template for your inverter sets them to the appropriate sensors.

If you have a 3-phase electricity supply and one inverter (and battery) on each phase then you will need to add one line for the load, import, export and PV sensors
for each of the 3 phases.

If you have a single-phase electricity supply and multiple inverters on the phase then you will need to add one line for each of the load and PV sensors.
You don't need multiple lines for the import or export sensors as each inverter will give the same total import or export information.

Edit if necessary if you have non-standard sensor names:

- **load_today** - Entity name for the house load in kWh today (must be incrementing)
- **load_power** - Current load power sensor in W (used with load_power_fill_enable to improve load_today data accuracy)
- **load_power_fill_enable** - When true (default), uses load_power to smooth load_today sensor data that moves in coarse steps, and to fill gaps where load_today lost readings. Set to false to disable this feature.
- **import_today** - Imported energy today in kWh (incrementing)
- **export_today** - Exported energy today in kWh (incrementing)
- **pv_today** - PV energy today in kWh (incrementing). If you have multiple inverters, enter each inverter PV sensor on a separate line.<BR>
If you have an AC-coupled inverter then enter the Home Assistant sensor for your PV inverter.<BR>
If you don't have any PV panels, comment or delete this line out of `apps.yaml`.

**Note:**: these '_today' entity names must all be *energy* sensors recording electricity measured over a time period, NOT *power* sensors which measure instantaneous power.  They must increase during the day and not have any gaps or reduce in value (other than at midnight).

See the [Workarounds](#workarounds) section below for configuration settings for scaling these if required.

If you have multiple inverters then you may find that the **load_today** figures are incorrect as the inverters share the house load between them.
In this circumstance, one solution is to create a Home Assistant template helper to calculate house load from {pv generation}+{battery discharge}-{battery charge}+{import}-{export}.
The example below is defined in `configuration.yaml` (not the HA user interface) so it only updates every 5 minutes rather than on every underlying sensor state change:

e.g.

```yaml
# Home consumption energy sensor, updated every 5 minutes instead of the default of every sensor state change
template:
  - trigger:
      - platform: time_pattern
        minutes: "/5"
    sensor:
      - name: "House Load Today"
        unique_id: "house_load_today"
        unit_of_measurement: kWh
        state_class: total
        device_class: energy
        state: >
          {% set pv_xxx = states('sensor.givtcp_xxx_pv_energy_today_kwh') %}
          {% set pv_yyy = states('sensor.givtcp2_yyy_pv_energy_today_kwh') %}
          {% set dis_xxx = states('sensor.givtcp_xxx_battery_discharge_energy_today_kwh') %}
          {% set dis_yyy = states('sensor.givtcp2_yyy_battery_discharge_energy_today_kwh') %}
          {% set chg_xxx = states('sensor.givtcp_xxx_battery_charge_energy_today_kwh') %}
          {% set chg_yyy = states('sensor.givtcp2_yyy_battery_charge_energy_today_kwh') %}
          {% set import = states('sensor.givtcp_xxx_import_energy_today_kwh') %}
          {% set export = states('sensor.givtcp_xxx_export_energy_today_kwh') %}
          {% if pv_xxx in ['unknown','unavailable'] or
              pv_yyy in ['unknown','unavailable'] or
              dis_xxx in ['unknown','unavailable'] or
              dis_yyy in ['unknown','unavailable'] or
              chg_xxx in ['unknown','unavailable'] or
              chg_yyy in ['unknown','unavailable'] or
              import in ['unknown','unavailable'] or
              export in ['unknown','unavailable'] %}
              {{ this.state }}
          {% else %}
              {% if now().hour == 0 and now().minute < 1 %}
                0.0
              {% else %}
                  {% set load = (import | float(0)
                    + pv_xxx | float(0)
                    + pv_yyy | float(0)
                    + dis_xxx | float(0)
                    + dis_yyy | float(0)
                    - export | float(0)
                    - chg_xxx | float(0)
                    - chg_yyy | float(0)) | round(2) %}
                  {% set previous = this.state | float(0) %}
                  {{ [load, previous] | max }}
              {% endif %}
          {% endif %}
```

The template looks complex but it ensures that if any of the underlying sensors is unavailable, the load sensor returns the previous energy value, at midnight the sensor resets to zero properly,
and during the day the sensor can only ever increase, never decrease.

### GivEnergy Cloud Data

If you have an issue with the GivTCP data, Predbat can get the required historical data from the GivEnergy cloud instead. This data is updated every 30 minutes.
Connecting to the cloud is less efficient and means that Predbat will be dependent upon your internet connection and the GivEnergy cloud to operate.

- **ge_cloud_data** - When true Predbat will connect to the GivEnergy cloud rather than GivTCP sensors for historical load_today, import_today and export_today inverter data
- **ge_cloud_serial** - Set the inverter serial number to use for the cloud data. Optional while GivEnergy Cloud Direct (`ge_cloud_direct`) is running, which supplies the serial of its first inverter (the first battery behind a Gateway)
- **ge_cloud_key** - Set to your API Key for the GE Cloud (long string). With a Predbat.com partner connection (**ge_cloud_auth_method**: `oauth`) it instead holds the partner access token supplied by Predbat.com, and may be left out when **ge_cloud_token_hash** is set
- **ge_cloud_auth_method**, **ge_cloud_token_expires_at** and **ge_cloud_token_hash** - the partner connection state supplied by Predbat.com, shared with GivEnergy Cloud Direct - see [GivEnergy partner connection](#givenergy-partner-connection-predbatcom). **ge_cloud_token_hash** is a credential, keep it in `secrets.yaml`

If the partner connection cannot be authorised, Predbat keeps the last good cloud history rather than replacing it, marks GivEnergy Cloud Data as unhealthy and asks you to reconnect GivEnergy in Predbat.com.

When GivEnergy Cloud Direct reports a GivEnergy EMS the cloud data is not used: Predbat takes its load history from **load_today**, exactly as if **ge_cloud_data** were false, and goes back to the cloud data by itself if the EMS is no longer reported.

If you need to create a **ge_cloud_key**, in the GivEnergy cloud portal:

- Click 'Account Settings' in the menu bar (icon of a person overlaid with a cogwheel)
- Click 'Manage Account Security' then 'Manage API Tokens' then 'Create API Token'
- Enter a name for the token e.g. 'Predbat'
- Select 'No expiry' for the token expiry duration, or choose a fixed duration but remember to create a new token before it expires as Predbat's access will stop once the token expires
- Ensure that 'api:inverter' is ticked
- Create token
- Finally, copy/paste the token created into `secrets.yaml` as **ge_cloud_key** and reference it from `apps.yaml` - see [Storing secrets](#storing-secrets)

i.e.

```yaml
  ge_cloud_key: !secret ge_cloud_key
```

### GivEnergy Cloud controls

Predbat supports GE Cloud controls directly from inside Predbat. When enabled Predbat will connect directly with the GE Cloud and expose
the controls of your inverter inside home assistant.

*Note:* With **ge_cloud_automatic** set to true, as the `givenergy_cloud.yaml` and `givenergy_ems.yaml` templates do, Predbat points `apps.yaml` at these controls itself; otherwise you have to configure `apps.yaml` to point to them.

- **ge_cloud_direct** - Set to true to enable GE Cloud direct access
- **ge_cloud_key** - Set to your API Key for the GE Cloud (long string), or the Predbat.com partner access token in OAuth mode - see [GivEnergy partner connection](#givenergy-partner-connection-predbatcom)
- **ge_cloud_inverter_control** - Optional, defaults to true. Set to false to monitor the inverter without Predbat controlling it
- **ge_cloud_poll_settings** - Optional, defaults to false. Set to true to read every inverter register every 10 minutes instead of only as needed
- **ge_cloud_status_poll_minutes** - Optional, defaults to 5. How often the inverter's live status and meter are read: 5, 10, 15 or 30 minutes. With a personal API key use 15, or 30 with an EV charger, an EMS, more than one inverter or `ge_cloud_data`, to stay within GivEnergy's daily allowance
- **ge_cloud_evc_direct** - Set to true instead of **ge_cloud_direct** to use GE Cloud for a GivEnergy EV charger only, leaving the inverter alone

#### GivEnergy partner connection (Predbat.com)

On Predbat.com, GivEnergy can instead be connected through GivEnergy's partner OAuth flow. Predbat.com then supplies the connection itself, so there is no personal API key and these settings are generated for the instance rather than copied into a user's `apps.yaml`:

```yaml
  ge_cloud_direct: true
  ge_cloud_key: !secret ge_cloud_key
  ge_cloud_auth_method: oauth
  ge_cloud_token_expires_at: '2026-12-01T23:00:00Z'
  ge_cloud_token_hash: !secret ge_cloud_token_hash
```

- **ge_cloud_auth_method** - `oauth` for a Predbat.com partner connection; leave unset (or `api_key`) to use a personal API key
- **ge_cloud_key** - in OAuth mode this holds the short-lived partner access token supplied by Predbat.com, not a personal API key. If it is unavailable, Predbat requests an access token for the site from Predbat.com
- **ge_cloud_token_expires_at** - when the supplied access token expires, so Predbat can refresh it before then
- **ge_cloud_token_hash** - identifies the token version so Predbat.com can avoid refreshing the same rejected token twice. It is used in `oauth` mode

Predbat.com manages all four values. Treat **ge_cloud_key** and **ge_cloud_token_hash** as sensitive. GivEnergy Cloud Direct still needs **ge_cloud_direct** or **ge_cloud_evc_direct**, and GivEnergy Cloud Data still needs **ge_cloud_data**, to start.

If GivEnergy refuses the partner connection, the Predbat status asks you to reconnect GivEnergy in Predbat.com rather than to check an API key.

## Load filtering

By default, if Predbat sees a gap in the historical load data it will fill it with average data. This is to help in the cases of small amounts of lost data.
For entire lost days you should change **days_previous** to point to different days(s) or include 3 or more days and if you set **switch.predbat_load_filter_modal** to On,
the lowest day's historical load will be discarded.

- **load_filter_threshold** - Sets the number of minutes of zero load data to be considered a gap (that's filled with average data), the default is 30.
To disable, set it to 1440.

- **load_power_fill_enable** (default true) helps to improve the accuracy of historical load data by using instantaneous power readings to smooth
out load_today sensors that update infrequently (e.g., sensors that increment in kWh units may only update every hour). Where load_today is only waiting for its next step, it decides how much energy was used and load_power only when, so a power sensor that is somewhat off calibration doesn't change your load totals; load_power only adds energy where load_today lost readings and never made them up, and for the time since load_today's last step. A load_power that is more than about twice off can be mistaken for lost readings. This preprocessing happens before
the main load data analysis and can significantly improve prediction accuracy, especially for systems with coarse-grained energy sensors. Set to 'false' to turn this feature off.

- **load_history_fill_enable** (default true) fills the days before your load_today sensor's history starts from the history of Predbat's own `predbat.load_energy_h0`
sensor, which records today's load every cycle and keeps its name when your load sensor changes. This helps when you switch load_today to a different sensor (for example
after changing inverter), where the new sensor has no history for the days before the switch. Where load_today has no history for at least a day back from the oldest day
Predbat looks at, that stretch is filled with the load predbat.load_energy_h0 recorded at the time, and those days are counted as available history again. Stretches inside
load_today's own history where it did not move are not filled this way, because predbat.load_energy_h0 was recorded from the same sensor then; they are left for
load_power_fill_enable and the average gap filling above. How far back this can reach depends on how long Home Assistant keeps history (10 days by default).
Set to 'false' to turn this feature off.

e.g.

```yaml
  load_filter_threshold: 60
  load_power_fill_enable: false
  load_history_fill_enable: false
```

See [Load filtering warning in FAQ's](faq.md#i-see-repeated-log-messages-warn-found-1-periods-of-zero-load-with-power-data-filling-using-power-integration).

## iBoost energy

- **iboost_energy_today** - Set to a sensor which tracks the amount of energy sent to your solar diverter, which can also be used to subtract from your historical load
for more accurate predictions.

The iboost energy sensor should reset to zero each day so if your source sensor doesn't, then its recommended to wrap it in a utility meter and configure Predbat to use the utility meter.

## Inverter control configurations

NB: literal numeric values for the power-limit settings below (`inverter_limit`, `pv_ac_limit`, `export_limit`, `inverter_limit_charge`, `inverter_limit_discharge`, `inverter_limit_export`, `inverter_limit_charge_dc`, `battery_rate_max`, `inverter_battery_rate_min`) must always be in **watts** — e.g. `7300` for a 7.3 kW inverter, never `7.3`. Predbat's unit auto-conversion only fires when the value is a sensor reference (it reads `unit_of_measurement` from the HA entity); for literal values there is no entity to read, so the raw number is taken as watts. A literal `inverter_limit: 7.3` will be interpreted as 7.3 W and clamp `battery_draw` to ~0.0006 kWh per 5-min step, producing a plan that looks like Predbat refuses to discharge the battery.

### **inverter_limit**

One per inverter.

Controls the way Predbat models your inverter, this does not change the way it is controlled.

When set, it defines the maximum AC output power in watts for your inverter.
This is used by Predbat in calculating the plan to emulate clipping that occurs in the inverter when your solar produces more than the inverter can handle,
but it won't be that accurate as the source of the data isn't minute-by-minute.

For a Hybrid inverter make sure the Hybrid Inverter toggle is on, you should set the inverter limit to be the maximum power of the inverter in Watts e.g. a 5kW inverter will have a limit of 5000.
If you have a separate Micro Inverter for your PV then you should add its power to the inverter limit

For an AC Coupled inverter make sure the Hybrid Inverter toggle is off and set this to the power of your AC Coupled inverter.
Do not add on separate Micro Inverters to the total power.

If you have multiple inverters then set the value of each one in a list format.

Example:

```yaml
  inverter_limit: 5000   # 5 kW — must be in watts when set as a literal
```

NB: inverter_limit is ONLY used by Predbat to improve the quality of the plan, any solar clipping is done by the inverter and is not controlled by Predbat.
See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **pv_ac_limit**

Optional, applies to **non-hybrid (AC coupled) inverters only**.

Controls the way Predbat models the maximum AC output of your PV system.
This does not change the way the inverter is controlled.

When set, defines the maximum AC output power in watts for your PV system (e.g. microinverters).
This is used by Predbat to model clipping that occurs when your PV generation exceeds the AC output limit,
for example if you have microinverters with a rated maximum AC output.

This setting is ignored for hybrid inverters (`inverter_hybrid: true`) because in a hybrid system the PV
connects directly to the DC bus and clipping is already modelled via `inverter_limit`.

Example:

```yaml
  pv_ac_limit: 3600
```

NB: pv_ac_limit is ONLY used by Predbat to improve the quality of the plan, any solar clipping is done by the inverter and is not controlled by Predbat.
See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **export_limit**

One per inverter (optional).

Controls the way Predbat models your inverter, this does not change the way it is controlled.

When set defines the maximum watts of AC power your inverter can export to the grid at (e.g. 2500).
This is used by Predbat in calculating the plan to emulate your inverter's software export limit setting that you will have if your G98/G99
approval was lower than your maximum inverter power (check your install information for details).

If you do not set an export limit then it is assumed to be unlimited (and thus limited by your inverter or PV system).

With **givtcp_rest**, **ge_cloud** and some other integrations, Predbat reads the limit from the inverter itself when you do not set one - see the section for your integration.

See [Systems that clip](customisation.md#systems-that-clip) for how Predbat plans around clipping and the trade-offs involved.

### **battery_export_permitted**

One per inverter (optional), an entity whose state is `on` or `off`.

Set it to an entity that reads `off` when your site may export spare solar but not battery energy, for example a Tesla Powerwall whose
installer left its export permission at Solar Only. While any inverter reads `off`, Predbat stops planning export windows. The battery
still covers the house load and spare solar is still exported, so unlike setting `export_limit` to 0 the rest of the plan stays accurate.

A missing or unavailable entity is treated as `on`. The Teslemetry component sets this for you with `teslemetry_automatic` on.

### **inverter_limit_charge** and **inverter_limit_discharge**

An optional list of values with one entry per inverter.

e.g.

```yaml
  inverter_limit_charge:
    - 4200

  inverter_limit_discharge:
    - 3000
```

When set in Watts, overrides the maximum charge/discharge rate settings used when controlling the inverter.

This can be used if you need Predbat to cap your inverter battery rate (e.g. due to grid import/export limitations or to charge overnight at a slower rate to reduce inverter/battery heating).
By default Predbat will normally configure all timed charges or discharges to be at the inverter's maximum rate and these options enable you to reduce that maximum rate.
[Low rate charging](customisation.md#inverter-control-options) could also be used to slow down Predbat's charge rate whilst still meeting the battery plan.

Some cloud integrations set these for you from the inverter's own reported ratings: SolisCloud and Sigenergy Cloud in automatic mode both set `inverter_limit_charge` and `inverter_limit_discharge` separately, with `battery_rate_max` as the larger of the two, so a battery that discharges faster than it charges is planned at both rates. A value you set in `apps.yaml` takes precedence.

With more than one inverter, these rates also decide how the fleet's SoC target is shared between the inverters. Each inverter is given a share of the energy to charge in proportion to its charge rate, or of the energy to discharge in proportion to its discharge rate, so the inverters finish together.
An inverter that is full (or at its reserve) is held there and the others take its share. Forced exports are shared by **inverter_limit_export** instead, see below.

### **inverter_limit_export**

An optional list of values with one entry per inverter.

e.g.

```yaml
  inverter_limit_export:
    - 2000
```

When set in Watts, caps the maximum discharge rate used specifically during forced export windows, without affecting the ECO mode discharge rate.

This is useful when you want to limit how fast the battery discharges to the grid during forced export periods (e.g. to reduce battery wear or meet grid export limits)
while still allowing the battery to discharge at full rate during ECO mode to cover house load.

The discharge [rate grid](#battery-rate-grids) is learned from forced exports, so Predbat measures them against this cap. A minute where the battery reached the cap records no battery limit, as the cap rather than the battery held it back.
A minute where the battery stayed below the cap is recorded as a battery limit: it also caps the ECO mode discharge Predbat plans at that SoC, and it shows on the Curves page. If this is set to 0 there are no forced exports, so no discharge evidence is gathered.

If not set, the value defaults to `inverter_limit_discharge` (or the inverter maximum if that is also not set).
Predbat will also use this rate when modelling the plan so the prediction accurately reflects the capped export rate.

With more than one inverter, a forced export's fleet SoC target is shared between the inverters in proportion to this rate, so a lower limit on one inverter gives it less to export and a higher per-inverter target SoC.
An inverter that reaches its reserve stops there and the others export the rest.

### **inverter_limit_charge_dc**

An optional list of values with one entry per inverter. Only relevant for hybrid inverters (`inverter_hybrid: true`).

```yaml
  inverter_limit_charge_dc:
    - 9200
```

When set in Watts, overrides the maximum DC battery charge rate used in Predbat's prediction model when solar is available.
This does not change how the inverter is controlled.

On a hybrid inverter, solar panels connect directly to the DC bus. This means the battery can charge from solar at a rate higher than `inverter_limit` (the AC throughput ceiling)
because the energy never passes through the AC conversion stage.

By default Predbat uses the derived `battery_rate_max_charge` value (calculated from `battery_rate_max` and `inverter_limit_charge`) to cap all ECO-mode battery charging,
which can underestimate how fast the battery fills from solar if your battery can charge at a faster DC rate.

When `inverter_limit_charge_dc` is set, Predbat uses it as the ceiling for DC solar charging in ECO mode instead of `battery_rate_max`.
Set it to the maximum DC charge rate of your battery system in Watts if this rate is higher than the normal maximum AC charge rate.

Note that for hybrid inverters the `inverter_limit` only applies to AC charging (grid) and not DC charge (from solar).

### **inverter_can_charge_during_export**

Global setting, defaults to `true`.

Controls the way Predbat models your inverter, this does not change the way it is controlled.

During a force export **or freeze export** period, if the generated solar exceeds the inverter limit or the export limit then the inverter will scale back the export rate.
If this setting is `true` then the inverter is able to charge the battery from excess PV while still in Force Export or Freeze Export mode.
If this setting is `false` then the inverter will not charge the battery and the excess PV will be lost.

For Freeze Export specifically, this means that during a solar surplus the battery still holds its SoC flat while the export limit alone can absorb all that surplus - it only starts charging once solar genuinely exceeds what load and the export limit together can use.

Freeze Export recapture also depends on your inverter type, not just this setting. Most inverters implement Freeze Export by simply disabling charging, so PV beyond the export limit really is clipped and lost; only inverters with a genuine "Feed-in First" mode - which prioritises house load, then export, then the battery - recapture it. Today that means FoxESS, plus the five cloud integrations that switch the inverter into an export-first work mode for the freeze: FoxCloud ("Feedin", written into the scheduler slots Predbat already programmes), SolisCloud ("Feed-in priority"), SolaxCloud ("Feed-in"), SunsynkCloud and DeyeCloud (both "Selling First"). Predbat knows which is which from your inverter type and models the two differently, so setting `inverter_can_charge_during_export` to `true` will not make a non-Feed-in-First inverter charge during Freeze Export. Force Export is unaffected and is still controlled by this setting alone.

### **inverter_freeze_export_discharge_rate**

Global setting, defaults to `0` (disabled).

Controls the way Predbat models your inverter, this does not change the way it is controlled.

Freeze Export disables charging but leaves the inverter in Demand mode, so by default Predbat models the battery as still discharging to cover house load whenever load exceeds solar - only charging is prevented.

Some inverters (observed on AlphaESS) do not behave that way: instead of covering house load they only leak a small fixed battery discharge during Freeze Export. If your inverter behaves this way, set this to the observed battery-side discharge rate in Watts so Predbat's prediction model matches reality.

This does not apply to the built-in [AlphaESS Cloud](#alphaess-cloud-api) component, which cannot deliver Freeze Export at all - the observation above is necessarily from an AlphaESS controlled by some other means, since the Open API cannot disable charging.

```yaml
  inverter_freeze_export_discharge_rate: 269
```

When set, Predbat feeds this rate into the normal AC balance during a Freeze Export period instead of the load-covering discharge: house load consumes it first, and any surplus may reach the grid, subject to the battery reserve and the physical export limit. Leave this at `0` (the default) if your inverter discharges to cover house load during Freeze Export.

## Controlling the Inverter

There are a few different ways to control your inverter:

- Home Assistant entity controls (standard)
- GivTCP REST Interface (GivEnergy Inverters only)
- Service API
- MQTT API

### Home Assistant entity inverter control

Predbat can control inverters by updating Home Assistant entities.

The template `apps.yaml` for is pre-configured with regular expressions for many configuration items, but some of them may need updating to match your system.

If you only have a single inverter then the second inverter lines can be commented out if so desired or left in place (as they are ignored).

The **givtcp_rest** line should be commented out/deleted on anything but GivTCP REST mode.

#### Charge/Discharge rate

- **charge_rate** - Battery charge rate entity in watts
- **discharge_rate** - Battery discharge rate entity in watts

or

- **charge_rate_percent** - Battery charge rate entity in percent of maximum battery charge rate (0-100)
- **discharge_rate_percent** - Battery discharge rate entity in percent of maximum battery discharge rate (0-100)

or

- **timed_charge_current** - Battery charge rate entity in amps
- **timed_discharge_current** - Battery discharge rate entity in amps

#### Battery Information

- **battery_voltage** - Nominal maximum battery voltage (not current battery voltage) - only needed for inverters controlled via Amps and used internally by Predbat to convert Watts to Amps to control the inverter.
- **battery_rate_max** - Sets the maximum battery charge/discharge rate in watts (e.g. 6000).  For GivEnergy inverters this can be determined from the inverter, but must be set for non-GivEnergy inverters or Predbat will default to 2600W.
Predbat also uses **battery_rate_max** when learning the [rate grids](#battery-rate-grids), looking for charging at 95% of the max charge rate (**inverter_limit_charge** when that is lower) and forced exports at 95% of the max export rate (**inverter_limit_export**, else **inverter_limit_discharge**, when lower).
Be careful of setting the rate at a value higher than your inverter can handle for grid charging in order for Predbat to be able to find the historical 'full rate' charging/discharging needed to learn them.
- **soc_max** - Entity name for the maximum charge level for the battery in kWh.
If not set or set to 0, Predbat will attempt to automatically determine the battery size by analyzing historical charging data from `soc_percent` and `battery_power` sensors.
This requires at least several days of historical data with charging periods of 15% or more SoC change. If automatic detection fails, you must manually set this value.
- **soc_max_fallback** - Optional. The battery size in kWh (or an entity giving it) to plan with while `soc_max` is unset and Predbat has not yet estimated the size from charge history - without it Predbat uses 8 kWh. Unlike `soc_max` it is never treated as the battery's nominal size, so it does not constrain the estimate: once one exists it is used instead, however far it is from the fallback.
Some inverter integrations (e.g. Sunsynk) set this automatically from a capacity the inverter reports but cannot be trusted.
- **battery_size_power** - Optional. A battery power sensor (W, same sign convention and `battery_power_invert` as `battery_power`) used only for estimating the battery size from charge history, in place of `battery_power`. Set it when a more accurate battery-side reading exists for sustained charging than the one used for live power - Sunsynk sets it automatically to the battery management system's own power.
- **battery_min_soc** - When set limits the target SoC% setting for charge and discharge to a minimum percentage value. Don't point it at the same entity as **reserve**: that entity holds whatever reserve Predbat last wrote, so Predbat ignores `battery_min_soc` in that case and logs a warning
- **reserve** - sensor name for the reserve SoC % setting. The reserve SoC is the lower limit target % to discharge the battery down to.
Can also be set to a fixed percentage rather than an entity name for inverters that have no reserve register to point at -
the supplied Huawei and Sofar templates do this. A fixed value tells Predbat what the inverter is set to so it can be modelled,
but Predbat cannot then change the reserve, so `switch.predbat_set_reserve_enable` has nothing to write to and Predbat logs a
warning if something tries. This is true of any setting given a fixed value in place of an entity name.
- **battery_temperature** - Defined the temperature of the battery in degrees C (default is 20 if not set).
- **givtcp_battery_dod** - Optional depth of discharge for a GivTCP (REST) battery, one per inverter.
GivTCP does not report DoD, so set this if your battery cannot use its full nameplate capacity (e.g. 0.8 for an 80% DoD
battery). It defaults to 1.0, except for a directly connected All-in-One (device type code 80xx), where it defaults to
13.5 divided by the capacity GivTCP reports, because GivTCP reports the AIO's gross capacity. Predbat publishes `battery_soh` (measured capacity / design capacity) and combines it with this value into
`battery_dod_soh`, which `battery_scaling` is pointed at - so the planned battery size is design capacity x SoH x DoD.
SoH comes from the per-module `Battery_Capacity` vs `Battery_Design_Capacity` the BMS reports under `Battery_Details`.
A `battery_scaling` you set in `apps.yaml` wins over this: Predbat then plans with your value and ignores the reported SoH and `givtcp_battery_dod`.
A `battery_scaling` of 1.0 (as older templates shipped) counts as not set, so discovery still applies.
- **battery_calibration** - Optional sensor name reporting whether the battery is currently being calibrated (`on`/`off`).
A calibration cycle deliberately drives the battery outside its normal SoC range, so while one is running any plan would be
wrong and Predbat disables itself for that inverter. Leave unset if your inverter does not report this - an absent sensor
means "never calibrating". Set automatically for GivTCP (REST) users.

#### Power Data

One entry per inverter:

- **battery_power** - Current battery power in W or kW

Battery power should be positive for discharge and negative for charge, if your sensor is the other way around then set **battery_power_invert** to `true`

- **pv_power** - Current PV power in W or kW
- **load_power** - Current load power in W or kW
- **grid_power** - Current grid power in W or kW

Grid power should be negative for import and positive for export, if your sensor is the other way around then set **grid_power_invert** to `true`

e.g:

```yaml
  battery_power:
    - sensor.givtcp_{geserial}_battery_power
  battery_power_invert:
    - false
  grid_power:
    - sensor.givtcp_{geserial}_grid_power
  grid_power_invert:
    - false
  pv_power:
    - sensor.givtcp_{geserial}_pv_power
  load_power:
    - sensor.givtcp_{geserial}_load_power
```

NB: If you have a GivEnergy inverter and have [configured REST inverter control](#rest-interface-inverter-control) then the above power data sensors configured in `apps.yaml` will be ignored in preference of using data retrieved from the inverter via REST API calls.  To override this behaviour and use the configured sensors, set **givtcp_rest_power_ignore** to `true`.

If you are using the LoadML feature of Predbat and have multiple inverters that share the load, you will need to create a template load power sensor in `configuration.yaml` (you can't currently configure time-pattern trigger templates in the UI):

```yaml
# Home consumption power sensor, updated every 5 minutes instead of the default of every sensor state change
- trigger:
    - platform: time_pattern
      minutes: "/5"
  sensor:
    - name: "House Load Power"
      unique_id: "house_load_power"
      unit_of_measurement: kW
      device_class: power
      state_class: measurement
      state: >
        {% set pv_xxx = states('sensor.givtcp_xxx_pv_power') %}
        {% set pv_yyy = states('sensor.givtcp2_yyy_pv_power') %}
        {% set bat_xxx = states('sensor.givtcp_xxx_battery_power') %}
        {% set bat_yyy = states('sensor.givtcp2_yyy_battery_power') %}
        {% set grid = states('sensor.givtcp_xxx_grid_power') %}
        {% if pv_xxx in ['unknown','unavailable'] or
              pv_yyy in ['unknown','unavailable'] or
              bat_xxx in ['unknown','unavailable'] or
              bat_yyy in ['unknown','unavailable'] or
              grid in ['unknown','unavailable'] %}
              {{ this.state }}
        {% else %}
          {{ (pv_xxx | float(0)
            + pv_yyy | float(0)
            + bat_xxx | float(0)
            + bat_yyy | float(0)
            - grid | float(0)) | round(2) }}
        {% endif %}
```

And configure your **load_power** entry in `apps.yaml` to use this sensor:

```yaml
  load_power:
  - sensor.house_load_power
  - 0
```

The dummy '0' entry is required to stop Predbat reporting an `apps.yaml` validation error from **load_power** as it is expecting one sensor per inverter.

If you have multiple GivEnergy inverters and are using REST mode, then you should set **givtcp_rest_power_ignore** to `true` in `apps.yaml` for both inverters so Predbat uses your custom load power sensor (and not the inverter sensors via REST which will be incorrect):

```yaml
  givtcp_rest_power_ignore:
    - true
    - true
```

If you have multiple inverters then you need to configure both battery and PV powers in `apps.yaml`, but only a single **grid_power** sensor with a dummy '0' value to prevent an `apps.yaml` validation error, e.g.:

```yaml
  battery_power:
    - sensor.givtcp_{geserial}_battery_power
    - sensor.givtcp2_{geserial2}_battery_power
  grid_power:
    - sensor.givtcp_{geserial}_grid_power
    - 0
  pv_power:
    - sensor.givtcp_{geserial}_pv_power
    - sensor.givtcp2_{geserial2}_pv_power
```

If a single sensor reports the battery power for the whole site (for example an EMS in front of several inverters, which GE Cloud configures for you),
put it on the first inverter and a dummy `0` on the others. Predbat then treats the first sensor as the total for every inverter, and the rate grids
learn it against the combined battery (every inverter's SoC and rated rate together) rather than against the first inverter alone:

```yaml
  battery_power:
    - sensor.ems_battery_power
    - 0
```

With that set up, the rate grids are only learned while every inverter's SoC and charge/discharge rate sensors have history; if one is missing they
keep the curves they have rather than learn from the first inverter alone.

#### Battery SoC

- **soc_kw** - Entity name of the battery SoC in kWh, should be the inverter one not an individual battery

or

- **soc_percent** Entity name of the battery SoC in percent of the maximum battery size, should be the inverter one not an individual battery

#### Inverter Info  

- **inverter_reserve_max** - When set defines the maximum reserve setting in % (default is 100)
- **inverter_mode** - Givenergy inverter mode control
- **inverter_time** - Inverter timestamp, used to track the last update of the inverter data
- **inverter_battery_rate_min** - Defines the minimum discharge/charge rate of the battery in watts (default is 0)

#### Schedule

- **charge_start_time** - Battery charge start time entity - can be a HA select entity in format HH:MM or HH:MM:SS or a HA time entity.
- **charge_end_time** - Battery charge end time entity - can be a HA select entity in format HH:MM or HH:MM:SS or a HA time entity.
- **discharge_start_time** - Battery discharge start time, same format as charge_start_time.
- **discharge_end_time** - Battery discharge end time, same format as charge_end_time.
- **charge_start_hour**, **charge_start_minute** - Battery charge start time for inverters with separate hour and minute control entities.
- **charge_end_hour**, **charge_end_minute** - Ditto for battery charge end time.
- **discharge_start_hour**,  **discharge_start_minute** - Ditto for battery discharge start time
- **discharge_end_hour** and **discharge_end_minute** - Ditto for battery discharge end time
- **charge_time** - Battery charge time entity for inverters that require a charge time expressed as a range in the format "*start hour*:*start minute*-*end hour*:*end minute*".
- **discharge_time** = Ditto battery discharge time expressed as a time range.
- **charge_limit** - Entity name for used to set the SoC target for the battery in percentage (AC charge target)
- **charge_limit_enable** - Optional switch entity that enables the AC charge upper percent limit. When set, Predbat will turn this switch on whenever it writes a new charge limit value. Used by inverters (such as GivEnergy via GE Cloud) that have a separate enable/disable control for the charge limit register.
- **scheduled_charge_enable** - Switch to enable/disable battery charge according to the charge start/end times defined above.
- **scheduled_discharge_enable** - Switch to enable/disable battery discharge according to the discharge start/end times defined above.
- **discharge_target_soc** - Set the battery target percent for timed exports, will be written to minimum by Predbat.
- **pause_mode** - GivEnergy pause mode register (if present)
- **pause_start_time** - scheduled pause start time (only if supported by your inverter)
- **pause_end_time** - scheduled pause start time (only if supported by your inverter)
- **idle_start_time** - start time for idle (Eco) mode, for an inverter with **has_idle_time** (no built-in inverter type uses it)
- **idle_end_time** - end time for idle (Eco) mode, for an inverter with **has_idle_time** (no built-in inverter type uses it)

If you are using REST control the configuration items should still be kept as not all controls work with REST.

**Warning - window times are set to 00:00:00 on inverters with no enable switch:** if your inverter type has
[has_discharge_enable_time](inverter-setup.md#has_discharge_enable_time) set to False, Predbat has no switch to turn timed discharge off,
so it disables the discharge window by writing 00:00:00 to both **discharge_start_time** and **discharge_end_time** instead.
In Control charge & discharge mode it sets them back to 00:00:00 whenever no export is planned or running, and in any mode it also does it
when the Predbat mode or the read-only switch is changed. Predbat also keeps writing its planned charge window to **charge_start_time** and **charge_end_time**,
and if [has_charge_enable_time](inverter-setup.md#has_charge_enable_time) is also False it turns the charge window off the same way, by writing 00:00:00 to both:
in Control charge and Control charge & discharge modes whenever no charge is planned or running (for example while it waits for the next planned charge),
and in any mode when the Predbat mode or the read-only switch is changed.

If your inverter is controlled through services or a script and its **charge_time_format** is not "HH:MM:SS" (for example the SolaX Gen4+ Mode 8
template), leave **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** out of `apps.yaml`.
Predbat then creates its own `sensor.predbat_<inverter type>_<inverter number>_...` entities for them, e.g. `sensor.predbat_SOLAX_0_discharge_end_time`, and
writes the window times there. If you point them at your inverter's real time entities, Predbat overwrites those instead, and the 00:00:00 write
closes any window you set on the inverter yourself - for example a SolaX discharge window kept at 00:00-23:59 so the battery supplies the house.
Adding `set_charge_window: false` or `set_discharge_window: false` to `apps.yaml` does not stop these writes, see [has_time_window](inverter-setup.md#has_time_window).

Some inverters require a "button press" to be triggered by Predbat to update the charge/discharge schedules in the inverter after the appropriate HA entities have been set.

If your inverter features a combined charge/discharge update button, the **charge_discharge_update_button** can be set to the button name. e.g.:

```yaml
charge_discharge_update_button:
  - button.solis_charge_discharge
```

If your inverter has separate buttons for setting charging and discharging schedules on the inverter, set both **charge_update_button** and **discharge_update_button**. e.g.:

```yaml
charge_update_button:
  - button.solis_charge
discharge_update_button:
  - button.solis_discharge
```

The Predbat Gateway (Hub) sets this up itself: automatic configuration binds **schedule_write_button** to `switch.predbat_gateway_<serial>_schedule_write`.
A change to a charge or export slot start or end time, and an enable switched alongside it, is held by the Gateway and shown straight away on its select or switch, but not sent to the inverter until the schedule write switch is turned on.
The Gateway then sends the complete window in one command, followed by the enable, and the switch returns to off.
If the inverter refuses the window, the selects go back to showing the inverter's own schedule and Predbat writes the window again on its next update.
If you change a slot time by hand, turn the schedule write switch on afterwards; a change that is never written goes back to the inverter's schedule after 10 minutes.

*TIP:* Some older GivEnergy inverters such as the Gen 1 hybrid and AC3 inverter that have had firmware upgrades to introduce battery pause functionality do not have sufficient memory on the inverter to provide control of battery pause start and end times.
GivTCP does not recognise this and so still provides the select.givtcp_xxxx_battery_pause_start_time_slot and end_time_slot controls, but they do not work.<BR>
Predbat can report an error trying to set them, or they revert back to 00:00:00 after being changed by Predbat and there will also be errors setting these controls reported in the GivTCP log.<BR>
For these inverters the pause_start_time and pause_end_time entries should be commented out in `apps.yaml` to stop Predbat trying to use them.

See section below on [creating the battery charge power curve](#workarounds).

### REST Interface inverter control

For GivEnergy inverters Predbat can control the inverter directly via REST instead of via the Home Assistant GivTCP inverter controls detailed above.

When configured in `apps.yaml`, control communication from Predbat to GivTCP is via REST which bypasses some issues with MQTT.

- **givtcp_rest** - One entry per Inverter, sets the GivTCP REST API URL ([http://homeassistant.local:6345](http://homeassistant.local:6345)
is the normal address and port for the first inverter, and the same address but ending :6346 if you have a second inverter - if you don't have a second inverter
(or if you have multiple AIO's that are controlled through the gateway), delete the second line.<BR>
If you are using Docker then change 'homeassistant.local' to the Docker IP address.

*TIP:* You can replace *homeassistant.local* with the IP address of your Home Assistant server if you have it set to a fixed IP address.
This may improve reliability of the REST connection as it doesn't need to lookup the HA server IP address each time.

To check your REST is working open up the readData API point in a Web browser e.g: [http://homeassistant.local:6345/readData](http://homeassistant.local:6345/readData)

If you get a bunch of inverter information back then it's working!

With **givtcp_rest** set, Predbat reads the GivTCP REST API itself and publishes what it finds as its own
entities (`sensor.predbat_givtcp_0_*` and friends), then points its own settings at them - including
**inverter_type**, **num_inverters**, the control entities, and the daily energy totals **load_today**,
**import_today**, **export_today** and **pv_today**. You do not need to configure any of those by hand.

If part of your fleet is not on GivTCP - another vendor's inverter, or one you configure by hand -
keep **num_inverters** in `apps.yaml` set to the size of the whole fleet. Auto-configuration only ever
raises it, never lowers it: the inverters that answered on GivTCP take the first slots, and whatever you
configured for the inverters after them is left as you wrote it.

The four daily energy totals are the one exception to auto-configuration winning: if you name a sensor
of your own for **load_today**, **import_today**, **export_today** or **pv_today** in `apps.yaml`,
Predbat keeps yours. It reads days of recorded history back from these to build its load model, and
repointing them at a sensor it has only just created would throw that history away and leave it
planning with no load model until the days build back up. This applies per setting, so naming one of
the four by hand leaves the other three auto-configured. Everything else Predbat auto-configures here
is read as a current value rather than as history, and anything you set for those is still overridden.

**battery_temperature_history** is the exception to that exception: it is read as history, but it is
still pointed at the first answering inverter's `sensor.predbat_givtcp_<n>_battery_temperature`, the same sensor
**battery_temperature** reads. Predbat predicts the battery temperature forward from it, and a different
sensor - such as a GivTCP battery stack sensor that always reads 0 - would make it plan every charge at
your **battery_temperature_charge_curve**'s coldest rate. Only the last 24 hours are used, so switching
sensor costs at most a day of temperature trend.

**export_limit** is also left to you if you set it. Predbat publishes the inverter's own export limit
as `sensor.predbat_givtcp_<n>_export_limit` (from GivTCP's `Export_Limit`, which is 0 for a
zero-export site) and points **export_limit** at it only when `apps.yaml` does not set one. If your
`apps.yaml` value differs from what the inverter reports, the log says so once - delete the
`export_limit` line to use the inverter's figure instead. GivTCP v2 and three-phase inverters do not
report an export limit, so for those keep setting it by hand. If only some of your inverters report
one, Predbat leaves **export_limit** entirely to `apps.yaml` (deleting it would make every inverter
unlimited); the log still notes any inverter whose own figure differs, so you can correct its entry.

Predbat also publishes the battery flows and the lifetime counters -
`sensor.predbat_givtcp_<n>_battery_{charge,discharge}_today` and
`sensor.predbat_givtcp_<n>_{load,import,export,pv,battery_charge,battery_discharge}_total`. Nothing in
Predbat reads these - they are there for you, since on a REST-only setup (GivTCP's own Home Assistant
integration not installed) they are the only GivEnergy energy entities in Home Assistant, and grid
in/out, solar and battery in/out are the set its Energy Dashboard asks for.

- **givtcp_automatic** - Optional, defaults to `true`. Set to `false` to stop Predbat pointing its settings
at those entities, so you can configure `apps.yaml` yourself. The entities are still published either way,
so you can name them by hand - or point an individual setting at a sensor of your own.
With `givtcp_automatic` on (the default) Predbat's discovery also sets **switch.predbat_inverter_hybrid** from each inverter's
`Invertor_Type`: off for an AC-coupled or All-in-One model, on for a hybrid, and left alone when the type is unknown (see
[The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). GivTCP did not set this switch before. A value you set by hand is put
back on the next changed report (including after every restart); set [`inverter_hybrid_override`](#inverter_hybrid_override) to manage the switch yourself.

With `givtcp_automatic` on, Predbat's discovery configures the inverters from what GivTCP reports, as it does for GivEnergy
Cloud (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)):

- Each GivTCP endpoint that answers becomes a Predbat inverter, numbered in the order the endpoints answer. An endpoint that has
  not answered yet is not configured until it does, and Predbat says so once in the log.
- An inverter you configured by hand with a `givtcp_rest` entry (for example from the GivTCP template) is taken over by the GivTCP
  inverter at that URL, so it is not configured twice. `givtcp_rest` itself is never changed.
- `load_today`, `import_today`, `export_today`, `pv_today` and `export_limit` keep a value you set in `apps.yaml`.
- A setting GivTCP does not configure for an inverter, such as `battery_min_soc`, `battery_size_power`, or a pause control your
  inverter does not have, keeps the value you set in `apps.yaml` for that inverter.
- If you also use GivEnergy Cloud (`ge_cloud_automatic`) for the same inverter, Predbat configures it once, from GivTCP, and leaves
  GE Cloud running for its own data. Behind a GivEnergy EMS, GE Cloud configures the inverters instead, because GivTCP cannot drive an
  EMS yet; the log says so.
- A GivEnergy Gateway in front of two or more AIOs is configured as one inverter, through the Gateway, and an AIO endpoint behind it
  is left alone. A Gateway in front of a single AIO cannot control it: the AIO's own endpoint is used, and if you have not listed one
  in `givtcp_rest` Predbat warns you to add it.

Note that Predbat will always retrieve inverter information via REST, this configuration only applies to how Predbat controls the inverter.

- **givtcp_rest_power_ignore** - Optional, defaults to false. When set to `true` for a given inverter, Predbat will use the configured sensor entities
(load_power, pv_power, grid_power, battery_power) instead of reading power values from the GivTCP REST API.
This can be useful if you want to use alternative sensors or if the REST API power readings are unreliable. Set this to false (or omit) to use REST API power readings (default behavior).

### Service API

Some inverters have the Service API enabled, this allows the configuration to call an arbitrary Home Assistant service to start/stop charging and discharging

- **charge_start_service** - Should be set to a service that is called when charging starts
- **charge_freeze_service** - If your inverter supports charge freeze set to a service that starts this mode
- **charge_stop_service** - Should be set to a service that is called when charging/charge freeze stops

- **discharge_start_service**  - Should be set to a service that is called when force export (discharge) starts
- **discharge_freeze_service** - If your inverter supports export freeze set to a service that starts this mode
- **discharge_stop_service** - Should be set to a service that is called when export/export freeze stops

Services that are not configuration will not be called.

Example service is below:

```yaml
  charge_start_service:
    service: switch.turn_off
    entity_id: "switch.sunsynk_inverter_use_timer"
```

See [Service API](inverter-setup.md#service-api) for details.

Note that **device_id** will be passed to the service automatically, or it can be set in `apps.yaml`.

### MQTT API

Some Inverters are enabled with an MQTT API, in this case certain MQTT messages are send via the HA MQTT service.

The **mqtt_topic** in `apps.yaml` set in the root of the MQTT topic (shown as **topic** below).

#### Set reserve

Called when the reserve (discharge-to %) is changed

topic: **topic**/set/reserve
payload: reserve

#### Set target soc

Called when the target (charge-to %) SoC is changed

topic: **topic**/set/target_soc
payload: soc

#### Set charge rate

Called to change the charge rate in Watts

topic: **topic**/set/charge_rate
payload: charge_rate

#### Set discharge rate

Called to change the discharge rate in Watts

topic: **topic**/set/discharge_rate
payload: discharge_rate

#### Set charge

Called when a charge is started

topic: **topic**/set/charge
payload: charge_rate

#### Set discharge

Called when a forced export (discharge) is started

topic: **topic**/set/discharge
payload: discharge_rate

#### Set auto

Called when a charge/discharge is cancelled and the inverter goes back to home demand mode.

topic: **topic**/set/auto
payload: true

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

Keep `solcast_api_key` in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](#storing-secrets).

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

Note you can omit any of these settings for a default value. They do not have to be exact if you use Predbat auto calibration for PV to improve the data quality.

## Energy Rates

There are a number of configuration items in `apps.yaml` for telling Predbat what your import and export rates are.

These are described in detail in [Energy Rates](energy-rates.md) and are listed here just for completeness:

- **plan_interval_minutes** - Sets time duration of the slots used by Predbat for planning
- **metric_octopus_import** - Import rates from the Octopus Energy integration
- **metric_octopus_export** - Export rates from the Octopus Energy integration
- **metric_octopus_gas** - Gas rates from the Octopus Energy integration
- **octopus_intelligent_slot** - Octopus Intelligent GO slot sensor from the Octopus Energy integration
- **octopus_saving_session** - Energy saving sessions event sensor from the Octopus Energy integration
- **octopus_saving_session_octopoints_per_penny** - Sets the Octopoints per pence
- **rates_import_octopus_url** - Octopus pricing URL (over-rides metric_octopus_import)
- **rates_export_octopus_url** - Octopus export pricing URL (over-rides metric_octopus_export)
- **metric_standing_charge** - Standing charge in pounds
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

## Car Charging Integration

Predbat can include electric vehicle charging in its plan and manage the battery activity so that the battery isn't discharged into your car when the car is charging
(although you can override this if you wish by setting the **switch.predbat_car_charging_from_battery** to On in Home Assistant).

If your EV charger is wired **outside** the inverter's CT clamp (i.e. the inverter cannot see the car charging as part of house load),
set **switch.predbat_car_energy_reported_load** to Off in Home Assistant. Predbat will automatically adjust its behaviour accordingly.

Details of configuring `apps.yaml` for EV charging are described in [Configure apps.yaml for your car charging](car-charging.md#configure-appsyaml-for-your-car-charging), and a list of these configuration items is included below for completeness:

- **num_cars** number of cars you want Predbat to plan for
- **car_charging_exclusive** for multiple EV's to indicate if they can be charged independently or not
- **car_charging_plan_enable** - Set to False to stop Predbat planning car charging (see [car charging documentation](car-charging.md#turning-off-predbats-car-planning))
- **car_energy_reported_load** - Set to False if your EV charger is wired outside the inverter's CT clamp (see [car charging documentation](car-charging.md#filtering-car-charging-energy-from-house-load))
- **car_charging_energy** - Energy consumed by your EV charger
- **car_charging_power** - Live power drawn by your EV charger, used for display only
- **octopus_intelligent_slot** - Octopus Energy integration 'intelligent dispatching' sensor that indicates
whether you are within an Octopus Energy "smart charge" slot
- **octopus_intelligent_smart_control** - Octopus Energy integration 'intelligent smart charge' switch, planned Octopus slots are ignored while it is off (see [car charging](car-charging.md#planned-car-charging))
- **octopus_intelligent_planned_slot** - Optional second sensor to take the planned charging slots from, leaving **octopus_intelligent_slot** to supply the completed ones
(see [car charging documentation](car-charging.md#taking-planned-slots-from-another-sensor))
- **octopus_ready_time** - Octopus Energy integration sensor for when the car charging will be completed by
- **octopus_charge_limit** - Octopus Energy integration sensor for car charging limit
- **octopus_slot_low_rate** - Whether Octopus Intelligent Slots reported will be at the lowest rate if at home
- **octopus_slot_max** - Maximum cheap rate dispatch time per midday-to-midday period, set in 30-minute slots (12 is 6 hours). It is counted in the minutes of each dispatch, so a 10-minute dispatch uses 10 minutes of it, and a minute that has passed in which Predbat saw no car charging (from `car_charging_now`) uses none of it. It is per Octopus account, so with more than one car it is shared between all the cars with an `octopus_intelligent_slot` entry, in clock time (see [Multiple cars with Octopus Intelligent Go](car-charging.md#multiple-cars-with-octopus-intelligent-go-iog))
- **intelligent_dispatch_billing** - `auto` (default), `octopus` or `window`: whether a planned dispatch half hour is billed cheap only when the car charges in it (`octopus`) or whenever the dispatch was in force (`window`, E.ON Next Drive Smart). `auto` picks `window` for the Kraken component on `kraken_provider: eon`
(see [car charging documentation](car-charging.md))
- **car_charging_planned** - Indicates when your EV is plugged in and planned to charge during low-rate slots.
- **car_charging_planned_response** - Values for the car_charging_planned sensor that indicate that the car is plugged in and will charge in the next low rate slot.
- **car_charging_plugged** - Optional, indicates only whether your EV is plugged in, even after its charge has finished. Used to reset the manual car SoC when the car is unplugged; **car_charging_planned** is not used for this, as many chargers turn it off when a charge finishes.
- **car_charging_now** - Sensor to indicate when the EV is charging, used to hold the house battery for the car. Either an on/off sensor or a charging power sensor (W or kW, 500W or more counts as charging)
- **car_charging_now_response** - Responses for car_charging_now to indicate that the car is charging (default `yes`, `on`, `enable`, `true` and `charging`). The sensor state must match one of them, ignoring case
- **car_charging_battery_size** - Car battery size in kWh
- **car_charging_limit** - Percentage limit the car is set to charge to
- **car_charging_soc** - Car's current charge level expressed as a percentage
- **car_charging_max_rate** - Optional, one entry per car: the car's own maximum charge rate in kW (a number or a sensor). The car is planned at whichever is lower, this or its charging rate, for every charger integration. A blank entry, 0, or a list shorter than the number of cars means no cap for those cars; a sensor that is briefly unknown/unavailable/none keeps the last cap. A single sensor rather than a list applies to every car
- **ohme_login** - Ohme EV charger account login
- **ohme_password** - Password for above Ohme account
- **ohme_automatic_octopus_intelligent** - Controls whether Predbat talks directly to the above Ohme account
- **wallbox_username** - Wallbox EV charger account email address
- **wallbox_password** - Password for the above Wallbox account
- **wallbox_automatic** - Register the Wallbox chargers with Predbat as cars (default `True`)
- **wallbox_control** - Let Predbat pause and resume the Wallbox chargers from its own car charging plan (default `False`)
- **wallbox_poll_seconds** - How often to poll the Wallbox cloud in seconds (default `120`)
- **hypervolt_username** - Hypervolt EV charger account email address
- **hypervolt_password** - Password for the above Hypervolt account
- **hypervolt_automatic** - Register the Hypervolt chargers with Predbat as cars (default `True`)
- **hypervolt_control** - Let Predbat stop and start the Hypervolt chargers from its own car charging plan (default `False`)

## myenergi Integration

If you have a myenergi Zappi EV charger or Eddi hot water diverter, Predbat can monitor them and, with `myenergi_automatic` on (the default),
automatically set **car_charging_energy** and **car_charging_planned** from your Zappis and **iboost_energy_today** from your first Eddi,
so those three keys need no `apps.yaml` entries of your own. Everything else about your car setup — **car_charging_battery_size**,
**car_charging_limit**, **car_charging_soc** and **car_charging_planned_response** — still comes from `apps.yaml` as usual.

The direct transport (the default) needs your hub serial number and an API key you generate yourself:

```yaml
  myenergi_hub_serial: '12345678'
  myenergi_api_key: !secret myenergi_api_key
```

The hub serial is the login for the direct API - it is sent as the HTTP digest username, with the API key as the password -
and not a filter naming which device to read, so there is no 'all devices' value and it cannot be left out. One serial is all
you need: Predbat asks for every device on the account in a single call and publishes each Zappi and Eddi it finds. If you have
no hub, use the serial of the device acting as one, which is the Zappi or Eddi the API key was generated against.

**Configuration options:**

- **myenergi_auth_method** - `direct` (default, local digest API) or `oauth` (official cloud API)
- **myenergi_hub_serial** - Hub serial number, printed on the hub and shown in the myenergi app - required when `myenergi_auth_method` is `direct`, and the serial of your Zappi or Eddi if you have no hub
- **myenergi_api_key** - API key generated at [myaccount.myenergi.com](https://myaccount.myenergi.com) (Advanced → API Key) - required when `myenergi_auth_method` is `direct`
- **myenergi_key** - OAuth access token, cloud transport
- **myenergi_token_hash** - OAuth refresh token hash, used to refresh `myenergi_key` automatically - at least one of `myenergi_key` or `myenergi_token_hash` is required when `myenergi_auth_method` is `oauth`
- **myenergi_token_expires_at** - OAuth access token expiry, used to trigger a refresh
- **myenergi_automatic** - Set to `false` to stop Predbat wiring the device sensors into **car_charging_energy**, **car_charging_planned** and **iboost_energy_today** automatically (default: `true`)
- **myenergi_automatic_zappi** - Set to `false` to wire only the Eddi half of the automatic configuration, leaving your Zappis out of **car_charging_energy**, **car_charging_planned**, **car_charging_power** and **car_charging_now** (default: `true`). This is what to use if you have an Eddi but charge your car with a different make of charger - turning **myenergi_automatic** off instead would drop the **iboost_energy_today** wiring too
- **myenergi_automatic_eddi** - Set to `false` to wire only the Zappi half of the automatic configuration, leaving your Eddi out of **iboost_energy_today** (default: `true`). This is what to use if your hot water diversion is handled elsewhere but you still want your Zappis wired as cars
- **myenergi_enable_controls** - Set to `false` for monitor-only operation (default: `true`)
- **myenergi_poll_seconds** - Poll interval in seconds, rounded to the nearest whole multiple of 60, minimum 60 and maximum 1800 (default: `60`)
- **myenergi_zappi_control** - Lets Predbat drive your Zappi from its car charging plan: Fast inside a planned charging window, Stopped outside one (default: `false`). Leave it off to keep Eco/Eco+ solar diversion between charging windows. Needs **myenergi_automatic**, **myenergi_automatic_zappi** and **myenergi_enable_controls**, since it is automatic configuration that maps each Zappi to a car. A `switch.predbat_myenergi_zappi_control` entity appears when control is on, on by default, so you can hand the Zappi back without editing apps.yaml; releasing restores the mode the Zappi had before Predbat took over, or Eco+ when nothing was saved. Note the manual boost switch will refuse while control is on, as myenergi only accepts a boost in Eco or Eco+.

The component only starts when at least one of `myenergi_api_key`, `myenergi_key` or `myenergi_token_hash` is set. That test is a plain any-of and does not look at `myenergi_auth_method`, so a credential belonging to the transport you did not select still starts the component — it then logs which setting is missing rather than failing silently.

See [Components - myenergi](components.md#myenergi-myenergi) for the full list of published entities, the boost controls, and a known limitation around very short charging or diversion sessions.

## AI Chat Agent

Predbat can add a Chat tab to the web interface, backed by a large language model. That can be a hosted service such as [OpenRouter](https://openrouter.ai), or a model running on your own machine through [Ollama](https://ollama.com) - with a local model nothing you ask, and nothing the tools return, leaves your network.

Everything the chat agent uses lives in one **chat** block. Endpoints go under **providers**, each named by you, so you can configure more than one and switch between them in the Chat tab:

```yaml
  chat:
    providers:
      openrouter:
        type: openrouter
        url: 'https://openrouter.ai/api/v1'
        model: nvidia/nemotron-3-ultra-550b-a55b:free
        api_key: !secret openrouter_api_key
      ollama:
        type: ollama
        url: 'http://localhost:11434/v1'
        model: gpt-oss:20b
      ollama_cloud:
        type: ollama
        url: 'https://ollama.com/v1'
        model: gpt-oss:120b
        api_key: !secret ollama_cloud_api_key
```

That is a complete, working example with all three kinds of endpoint - a hosted aggregator, a
server of your own, and Ollama's paid cloud - and you can delete whichever you do not want. The
local one shows `localhost`, which is only right if Ollama runs on the same machine as Predbat;
see [Reaching Ollama from Predbat](#reaching-ollama-from-predbat), because inside Home Assistant
it usually does not.

Every field above except **api_key** is optional. Left out, **type** is taken from the entry's
name and **url** and **model** from the defaults below - so `openrouter:` with just a key is a
working provider on its own.

You do not have to write this block by hand. The Chat tab's **Settings** dialog adds, edits and removes providers and saves them here for you, keeping the rest of the file - including your comments - as it was; see [Chat View](web-interface.md#chat-view). It never shows you a saved API key, and leaving the key box empty when editing a provider keeps whatever is already in the file.

**model** belongs to the provider rather than the block, because a model id only means anything to the endpoint serving it - `openai/gpt-4o-mini` does not exist on Ollama and `qwen3:latest` does not exist on OpenRouter.

Leave it out and the provider starts on a sensible default for its kind, so a newly configured endpoint answers straight away:

| Provider type | Default model |
| ------------- | ------------- |
| `openrouter` | `nvidia/nemotron-3-ultra-550b-a55b:free` - free, so a first question never bills you unexpectedly |
| `ollama` | `gpt-oss:20b` |
| `openai`, `local` | None - there is no sensible guess for an arbitrary endpoint, so pick one from the Chat tab |

You can change model at any time from the Chat tab's search box, and Predbat remembers your choice per provider, so switching between them does not lose it.

### Reaching Ollama from Predbat

`http://localhost:11434/v1` only works when Ollama is running on the same machine as Predbat, and
it usually is not - Predbat runs inside its Home Assistant container, so "localhost" there means
the container, not your desktop. Two things need doing:

1. **Let Ollama listen on the network.** Out of the box it only accepts connections from its own
   machine. In the Ollama desktop app, turn on **Expose Ollama to the network** in Settings. For a
   server or Docker install, set `OLLAMA_HOST=0.0.0.0` in its environment and restart it.
2. **Point Predbat at the host, not at localhost.** Use the machine's name or IP address -
   `http://192.168.1.50:11434/v1`, `http://my-desktop.local:11434/v1` - as the **url**.

If the URL is wrong or Ollama is not listening, the Chat tab says so rather than failing silently:
the model picker reports what went wrong instead of offering models, and **Fetch models** in the
Settings dialog gives the same message while you are still typing the address. A machine that
sleeps takes its models with it, so a desktop running Ollama needs to be awake when you ask
Predbat something.

### Ollama Cloud

Ollama also runs models on its own hardware, which you reach as an ordinary provider rather than
through your local server:

```yaml
  chat:
    providers:
      ollama_cloud:
        type: ollama
        url: 'https://ollama.com/v1'
        model: gpt-oss:120b
        api_key: !secret ollama_cloud_api_key
```

Two things to get right. The URL is `https://ollama.com/v1` - not `/api/v1`, which is a 404 - and
the model ids there are plain (`gpt-oss:120b`), without the `-cloud` suffix a *local* server uses
when it refers to a cloud model it has pulled.

Unlike your own machine, this is a paid service, so Predbat treats its models as billable: the
Chat tab's **Show only free models** box will hide all of them, and tells you how many are behind
it. The same provider type pointed at a local address is free, because it is your own hardware -
where Ollama runs decides which it is, not what the entry is called.

A hosted endpoint needs an **api_key**; a local one needs only a **url** and no key at all. The name is yours to choose - it is what appears in the Chat tab - so you can have two of the same kind:

```yaml
  chat:
    providers:
      desktop:
        type: ollama
        url: 'http://localhost:11434/v1'
      nas:
        type: ollama
        url: 'http://192.168.1.50:11434/v1'
      work:
        type: openai
        url: 'https://llm.example.com/v1'
        api_key: !secret work_llm_key
    turn_timeout: 1800
```

### System context

The model answers more usefully when it knows what your installation actually is - which inverter, how big the battery is, what the solar array faces, whether a car charger is involved - because it can then make sense of the sensor and entity names in your configuration instead of guessing from their labels alone.

Describe that once in **system_context**, either by hand or in the Chat tab's **Settings** dialog:

```yaml
  chat:
    providers:
      openrouter:
        type: openrouter
        api_key: !secret openrouter_api_key
    system_context: |
      Solar: 8 kWp array, 4 kWp east and 4 kWp west, on a GivEnergy hybrid inverter.
      Battery: 9.5 kWh, reserve normally 1.5 kWh.
      Car: Zappi charger on the drive, 7 kW, controlled by Octopus Intelligent Go.
      Tariff: Octopus Flux; import sensor is sensor.octopus_flux_import_rate.
```

Keep it to a few lines of plain text. Naming the hardware and the sensors or integrations that matter is usually enough; it is reference information for the model, not a place for instructions or long configuration dumps. **Do not put API keys, passwords or other secrets here** - unlike a provider's `api_key`, this text is sent to the model provider on every turn that includes it.

The context is optional per conversation. A **System context** checkbox in the Chat tab footer includes it in the chat you are reading and leaves it out of the others, and new chats default to including it. Changing the checkbox takes effect from your next message and rebuilds that conversation's cached prompt once, which is why it is worth setting before a long conversation rather than after. Editing the text itself takes effect from the first message after Predbat restarts to pick up the saved `apps.yaml`, and a conversation that has the context switched off ignores the edit.

Everything else the agent takes sits alongside **providers** in the same block, without the `chat_` prefix those settings used to carry.

**type** is only needed when the name does not already say which kind of endpoint it is. Left out, Predbat uses the entry's name if that is a provider it knows (`openrouter`, `ollama`, `openai`), and otherwise works it out from the URL - a `localhost` or private-network address needs no key, anything else does. Set it explicitly if the guess is wrong for your setup; `local` is the generic keyless option for an OpenAI-compatible server that is not Ollama.

An entry missing what it needs - a hosted endpoint with no key - still appears in the Chat tab's Settings dialog, marked as needing a key before it can answer, rather than silently vanishing.

The Settings dialog never shows a saved key, and keeps it when you edit an entry's other fields. If you change an entry's URL, type the key in again: Predbat only sends a saved key to the URL it was saved with, so listing models or saving with a new URL and a blank key is refused.

There is no separate enable switch: configuring an endpoint is what enables the feature, and the model is chosen in the Chat tab rather than here.

Before enabling this, read the [chat component's security note](components.md#security-note-chat): the web interface has no login unless you set [web_username and web_password](#web-interface), tool results (including log lines and configuration) are sent to whichever provider you have configured and on to whoever serves the model you choose, and a deleted conversation's stored copy is not removed immediately - it stays on disk until it expires.

**Configuration options:**

All of these live inside the **chat** block:

- **providers** - The named endpoints described above. Each takes **url**, **api_key**, **type** and **model**, all optional individually but needing enough between them to reach something
- **system_context** - Free text describing your installation, sent as part of the prompt in conversations where the Chat tab's **System context** toggle is on. Leave it out or empty to turn the feature off (default: none)
- **max_tokens** - Maximum tokens per completion; `0` leaves it to the model/provider's own default (default: `0`)
- **max_tool_rounds** - Maximum model round trips (completions) allowed within one turn before Predbat stops and asks you to continue. Every tool call the model makes inside one round trip still runs - this bounds round trips, not tool calls (default: `32`)
- **max_history** - Maximum recent messages sent to the model each turn, trimmed at a user-message boundary so a tool call and its reply are never split apart - bounds cost, not how much of the conversation is stored. `0` (the default) means unlimited - the whole conversation is sent every turn. A non-zero limit makes the request's starting point move as the conversation grows, which defeats prompt caching for the history, so leave it at `0` unless you specifically need to cap the request size (default: `0`)
- **max_conversations** - Maximum conversations kept; the least recently updated are pruned once you go over this (default: `20`)
- **expiry_days** - Days of inactivity before a conversation's stored copy expires (default: `30`)
- **turn_timeout** - Seconds a whole turn is allowed to run, across every round trip, before Predbat stops it (default: `1800`)
- **request_timeout** - Seconds a single completion request is allowed to run before it is treated as hung - bounds one request, not the whole turn (default: `300`)
- **fetch_allowlist** - Hosts the agent's `fetch_url` tool is allowed to reach, replacing rather than extending the default list (default: `springfall2008.github.io`, `github.com`, `raw.githubusercontent.com`)

Three switches also control the chat agent's behaviour once it is running. **switch.predbat_chat_confirm_writes** (on) holds every configuration change or plan override the agent proposes for your approval before it runs. **switch.predbat_ai_ha_state_enable** (on) lets it read any Home Assistant entity and its history, not just Predbat's own - turn this off if you would rather the model saw only Predbat's own data. **switch.predbat_chat_web_search** (off) lets the model search the wider web through OpenRouter's plugin, which costs roughly $0.001-0.015 per request on top of the model's own cost; it is the only one of the three that costs money, which is why it is the only one off by default. Searching Predbat's own documentation does not use it and works regardless.

See [Components - AI Chat Agent](components.md#ai-chat-agent-chat) for the full tool list and [the Chat tab](web-interface.md#chat-view) for how to use it.

## Watch List - automatically start Predbat execution

By default Predbat will run automatically every 5 minute and to execute the plan, and re-evaluate the plan automatically every 10 minutes.

You can manually force Predbat to start executing by turning **switch.predbat_active** on - see [Predbat's output data](output-data.md#basic-status).

Additionally Predbat can 'watch' a number of Home Assistant entities and if one of those changes, Predbat will automatically start executing.

This can be useful for EV owners such as to detect when you have plugged the EV in (for Predbat to stop the battery discharging), and with Intelligent Octopus Go if Octopus gives you additional charge slots.

In `apps.yaml`, uncomment (or add) the following lines, customising to the list of configuration items you have setup in `apps.yaml` and want Predbat to watch for changes for:

```yaml
  watch_list:
    - '{octopus_intelligent_slot}'
    - '{octopus_ready_time}'
    - '{octopus_charge_limit}'
    - '+[car_charging_planned]'
```

Note the notation for watch_list, a single value `apps.yaml` configuration item such as **octopus_intelligent_slot** is surrounded by curly bracket parenthesis {},
but for `apps.yaml` configuration items that can be a list such as **car_charging_planned** they are surrounded by +[ and ].

**car_charging_now** does not need to be in the watch list: Predbat already checks it every 15 seconds and re-plans as soon as the car starts or stops charging.

**octopus_saving_session** should not be in the watch list either: Predbat reads it on every update anyway, so watching it only adds extra re-plans that fall between the normal plan times.

**car_charging_soc** is best left out of the watch list too: Predbat reads it to plan the car's charge on every update, and a car SoC from a cloud integration changes while the car is out driving, so watching it re-plans for changes that do not matter.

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

These entries describe fixed future demand; Predbat does not choose their start time. YAML entries need a **start_time** and repeat every day, so a load is added on each day the plan covers. An API request may omit it to use the plan slot at which the request is received.

Predbat publishes each named load as a binary sensor, for example **binary_sensor.predbat_load_forecast_delta_dishwasher**, with a **target_times** attribute showing the generated slots, across every day the plan covers, and **total_energy** their sum. Attributes include **enabled**, **energy**, **slot_energy**, **load_mode**, **plan_interval_minutes**, **slots**, **total_energy**, **source**, **auto_expire**, **expires_at**, **requested_start**, and **requested_end**.

Forecasts created through **select.predbat_load_forecast_delta_api** are one-shot dynamic loads. Predbat publishes a delete button for these forecasts, for example **button.predbat_load_forecast_delta_dishwasher_delete**, and automatically removes them after their finish time. YAML entries are static load injections and do not get delete buttons; remove or edit them in `apps.yaml` instead.

To update a named load from a Home Assistant automation, call **select.select_option** on **select.predbat_load_forecast_delta_api** with the format `name?start_time=HH:MM&duration=hours&energy=kWh`:

```yaml
action: select.select_option
target:
  entity_id: select.predbat_load_forecast_delta_api
data:
  option: "dishwasher?start_time=20:00&duration=2.0&energy=1.2"
```

For one-shot API forecasts, an omitted **start_time** is frozen when the request is received. Sending an active command again preserves that request time; delete it first to create a fresh window.

## Balance Inverters

When you have two or more inverters it's possible they get out of sync so they are at different charge levels or they start to cross-charge (one discharges into another).
When enabled, balance inverters try to recover this situation by disabling either charging or discharging from one of the batteries until they re-align.

The Predbat configuration for balancing inverters is entirely through the
[Home Assistant controls for Balancing Inverters](customisation.md#balance-inverters); there is nothing to set
in `apps.yaml`.

Balancing used to have its own `balance_inverters_seconds` interval. It now runs as part of Predbat's normal
control cycle, so that setting has been removed - if it is still present in your `apps.yaml` it is ignored and
can be deleted.

## Config validation retries

`apps.yaml` is validated at startup and whenever its configuration changes. If a sensor you've mapped isn't populated yet at that exact moment
(e.g. a slower-starting integration during a Home Assistant restart), Predbat reports a configuration error - correctly, at the time. If that
sensor comes good on its own a few seconds later, Predbat automatically retries validation a few times, so a self-healed condition clears its
own error status rather than needing a manual restart.

```yaml
  validate_config_retries: 2
  validate_config_retry_minutes: 1
```

**validate_config_retries** sets how many times to retry after an initial validation failure - the default is 2. **validate_config_retry_minutes**
sets how long to wait between each retry - the default is 1 minute. Retries only happen after a validation failure; a clean `apps.yaml` is never
re-checked early. Set **validate_config_retries** to 0 to disable retries entirely and revert to the previous behaviour (a failed validation
persists until the next restart or config change).

## Workarounds

There are a number of different configuration items in `apps.yaml` that can be used to tweak the way Predbat operates and workaround
weirdness you may have from your inverter and battery setup.

### Base load

Sometimes the load predictions can yield near zero data due to inaccuracy of data (e.g. a second PV system not tracked, car data being unreliable, poor sensors).
In order to not get unrealistically low values you can set a base load value (in watts) which Predbat will use as a minimum load for a slot duration.

To set a base load set **base_load** as an integer value in watts. The default is 100 watts if not specified.

```yaml
   base_load: 300
```

The above example load forecasts will now not fall below 300 watts which would be 0.15 kWh in a (default) 30-minute period.

### Clock skew

```yaml
  clock_skew: minutes
```

Skews the local (computer) time that Predbat uses (from the computer that Predbat is running on).<BR>
Set to 1 means add a minute to the Predbat computer time, set to -1 means take a minute off the Predbat computer time.
This clock adjustment will be used by Predbat when real-time actions happen e.g. triggering a charge or discharge.

If your inverter's time is different to the time on the computer running Home Assistant, you may need to skew the time settings made on the inverter when you trigger charging or discharging.
Again 1 means the inverter is 1 minute fast and -1 means the inverter is 1 minute slow.

Separate start and end options are applied to the start and end time windows, mostly as you want to start battery activity late (not early) and finish early (not late).

You can adjust the charge and discharge times written to the inverter by setting the following in `apps.yaml`:

```yaml
  inverter_clock_skew_start: minutes
  inverter_clock_skew_end: minutes
```

Skews the setting of the charge slot registers vs the predicted start time

```yaml
  inverter_clock_skew_discharge_start: minutes
  inverter_clock_skew_discharge_end: minutes
```

Skews the setting of the discharge slot registers vs the predicted start time

Predbat compares the inverter's own clock against the computer clock on every update and reports the result in the log
(`Inverter time ..., Predbat computer time ..., difference N minutes`). None of the `inverter_clock_skew_*` settings are
applied automatically, so if that difference is 5 minutes or more Predbat also logs a `Warn:` line, repeated at most once
an hour per inverter, reminding you to correct the inverter clock or to compensate for it with the settings above.
At 30 minutes or more the warning becomes an error and Predbat will trigger your `auto_restart` commands if configured.
An uncorrected skew shifts the start and end of every charge and export slot Predbat writes, which typically shows up as
unexpected grid import at the edges of each window.

### Battery size scaling

```yaml
  battery_scaling:
    - scale
```

Default value 1.0. Multiple battery size scales can be entered, one per inverter on separate lines.

This setting is used to scale the battery-reported SoC kWh to make it appear bigger or larger than it is.
With GivEnergy inverters (and possibly other inverters) they treat all batteries attached to an inverter as in effect one giant battery,
if you have multiple batteries on an inverter that need scaling you should enter a composite scaling value for all batteries attached to the inverter.

*TIP:* If you have a GivEnergy 2.6 or 5.2kWh battery then it will have an 80% depth of discharge but it will falsely report its capacity as being the 100% size,
so set battery_scaling to 0.8 to report the correct usable capacity figure to Predbat.

*TIP:* Likewise, if you have one or multiple GivEnergy All-in-Ones (AIOs),
it will incorrectly report the 13.5kWh usable capacity of each AIO as 15.9kWh, so set battery_scaling to 0.85 to correct this.
Divide 13.5 by the capacity your AIO actually reports, as some report a larger figure (around 16.8kWh, which needs 0.8).
If Predbat talks to GivTCP over REST, it recognises a directly connected AIO and scales it to 13.5kWh usable by itself
(see **givtcp_battery_dod**), so you can leave battery_scaling out or at 1.0. Any other battery_scaling you set is kept.

If you are going to chart your battery SoC in Home Assistant then you may want to use **predbat.soc_kw_h0** as your current SoC (as this will be scaled)
rather than the usual *givtcp_SERIAL_NUMBER_soc* GivTCP entity so everything lines up.

```yaml
  battery_scaling_auto: true|false
```

Default false. When set to true Predbat will automatically calculate `battery_scaling` based on historical charge data rather than using the static value above.

The calculation uses `find_battery_size()` to estimate the actual usable battery capacity from historical charging periods and
compares it to the nominal capacity (`soc_max`). A 7-day rolling history of daily estimates is stored in the sensor
`sensor.predbat_soc_max_calculated` (or `sensor.predbat_soc_max_calculated_N` for inverter N > 0).
The sensor state is the trimmed mean of the history (the highest and lowest samples are discarded when 3 or more data points exist,
giving a stable average that is robust to occasional outliers).

The calculation is performed at most once per calendar day to avoid wasting compute resources.
On subsequent Predbat cycles in the same day the stored sensor state is used instead.
If the day's calculation finds no usable charge (it runs just after midnight UTC, before an overnight charge), it is retried hourly
until it does, so that night's charge is used the same morning. The time of the last attempt is kept on the sensor as `last_attempt`.

Charge periods are found from the sign of `battery_power` (negative while charging). If that sensor reads the other way round,
discharges are mistaken for charges and every one is rejected because the SoC fell (`soc_change_too_small`); when the
SoC fell by 3% or more in most of the rejected periods (a point or two is treated as sensor jitter), the
`Unable to find any suitable charge periods` warning then says the sensor probably has the wrong sign and which
`battery_power_invert` value to try.

The resulting `battery_scaling` is clamped to the range [0.8, 1.0] if `soc_max` is configured.
If `soc_max` is not set the estimate is used directly and stays an estimate: it is never written back as `soc_max`,
so later days are measured afresh rather than held near the first figure.

This is useful for batteries that degrade over time — the scaling will gradually reduce as the measured capacity drifts
below the nominal figure, without needing any manual adjustment.

### Import export scaling

```yaml
  import_export_scaling: scale
```

Default value 1.0. Used to scale the import & export kWh data from GivTCP if the inverter information is incorrect.

### Inverter rate minimum

```yaml
  inverter_battery_rate_min: watts
```

Optional, set in Watts, when set models a "bug" in the inverter firmware
in some models where if charge or discharge rates are set to 0 you actually get a small amount of charge or discharge.
The recommended setting is 200 for Gen 1 hybrids with this issue.

The value is per inverter, and Predbat adds them up across inverters. A single value applies to each inverter. With more than one
inverter you can instead give one value per inverter as a list, which must have an entry for each inverter:

```yaml
  inverter_battery_rate_min:
    - 200
    - 100
```

### Inverter reserve maximum

```yaml
  inverter_reserve_max: percent
```

Global, sets the maximum reserve % that may be set to the inverter, the default is 100.
Some inverters refuse to be set to 100 (for example some GivEnergy Gen 2 & Gen 3 inverters and AIO firmware versions), so the GivTCP and Huawei templates set it to 98: comment the line out or set it to 100 if your inverter allows setting it to 100%.

A single value applies to every inverter. With more than one inverter you can instead give one value per inverter as a list,
which must have an entry for each inverter:

```yaml
  inverter_reserve_max:
    - 100
    - 98
```

### Savings Max Charge Slots

Every day Predbat calculates the [financial savings you have made by running Predbat](output-data.md#cost-saving-data) vs not using Predbat to automate your battery activity.

The are calculated by default by comparing Predbat's activity to you having one fixed nightly charge slot set to charge at the lowest import rate with a target of 100%.

You can change the number of simulated charge slots for this comparison by setting:

```yaml
  calculate_savings_max_charge_slots: 1
```

If set to 0 then Demand (Eco) mode will be used as the baseline, or if non-zero then the maximum number of charging slots can be set (e.g. 2).

## Automatic restarts

If the app that is providing the inverter control stops functioning it can prevent Predbat from functioning correctly.
In this case, you can tell Predbat how to restart the app using a service.

Right now only communication loss with GE inverters is detectable but in the future other systems will be supported.

When enabled if communication is lost then the service configured will be triggered and can cause a restart which may restart the connection.
This may be useful with GivTCP if you have time sync errors or lose the REST service every now and again.

The auto_restart itself is a list of commands to run to trigger a restart.

- The **shell** command will call a 'sh' shell and can be used to delete files and suchlike.
- The **service** command is used to call a service and can contain arguments of **app** (or legacy **addon**) and/or **entity_id**. The configuration below is for GivTCP v3.

```yaml
  auto_restart:
    - shell: 'rm -rf /homeassistant/GivTCP/*.pkl'
    - service: hassio/app_restart
      app: 533ea71a_givtcp
```

NB: If you are running GivTCP v2 then the line '533ea71a_givtcp' must be replaced with 'a6a2857d_givtcp'
as the slug-id (Home Assistant App identifier) is different between GivTCP v2 and v3.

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

## Battery rate grids

Batteries do not always charge or discharge at their full rated rate: most tail off their charge rate near full and their discharge rate near empty, and many limit charging (and sometimes discharging) when cold.
Predbat models this with two **rate grids**, one for charging and one for discharging: the rate the battery reaches, as a fraction of its rated rate, at each SoC (0-100%) and each battery temperature.
The grids only affect the accuracy of the plan - Predbat still instructs the inverter to charge or discharge at the rate the plan chooses.

Predbat learns both grids from your battery's own history, automatically, and falls back to the curves you set in `apps.yaml` (below) where it has no evidence. Learning is on by default:

- **battery_rate_grid_auto** - set to `False` to plan with your `apps.yaml` curves only. The evidence is still gathered, so you can compare your curves with it on the Curves page.

- **fleet_power_curves_enable** - Multi-inverter sites only; has no impact on single-inverter sites. Default `False`. With this setting Off (False), Predbat plans a site with several inverters as one large site-wide battery. In practice the inverters don't run down or fill up together: an inverter with a smaller battery, a lower reserve, or a charge or discharge rate that you have overridden (for example held at zero) runs out, or fills, first. From that point the site can deliver only at the rate of the inverters that are left, and energy in an inverter that is held can't be delivered at all. Without this setting the plan keeps assuming the full rate from all inverters and counts that energy as available, so it can plan exports and avoid charges that the inverters can't deliver.<BR>
  With this setting On (True), Predbat works out how much the whole site can deliver at each level of overall charge, and plans within that. The charge and discharge limits are made separately for each part of the plan: from now to the end of the first charge window of an hour or more, then from there to the end of the next, and so on (consecutive slots count as one window). Discharge windows don't start a new part, because only a charge brings the inverters back to a known level. In the first part the limits start from each inverter's current SoC, so an inverter that fills up first stops taking charge when charging and one that has run down to its reserve stops delivering when discharging. After each window they start from where the inverters will be once they have charged for all the windows so far, at their own rates (the battery's slower charging near full is not allowed for), which is equally full if they all reach full and uneven if one runs out of time first.<BR>
  A charge window that is more than three plan intervals away (90 minutes at the default 30 minute slot size) is assumed to start from inverters that have run down to their reserve, because the house load will have reduced the inverter SoCs by then, and a charge window that is open or soon to open starts from the current SoC. An inverter drops out of a discharge when it reaches its own reserve (so an inverter with a higher reserve drops out first), and an inverter whose discharge rate is held at zero keeps its energy, which can't be delivered. Plans become more cautious about what the site can deliver and the plan's estimated cost can rise, because the plan is judged against what the inverters can actually deliver.<BR><BR>
  Limitations: the limits are built before Predbat has chosen the best plan, so they assume the plan charges as much as the charge windows allow. If the plan charges to a lower target, the inverters finish less full than assumed, and the plan can still count on a little more discharge than they can give. A charge or discharge rate override or reserve is assumed to last for the whole plan, so if you change one, Predbat picks it up when it next replans. Charge windows shorter than an hour are ignored when building the limits. With well-balanced inverters the setting makes no difference.<BR><BR>
  What to expect: this setting helps Predbat to determine whether the plan can be carried out with your inverters, it is not about saving money. In a set of 96 test scenarios (six tariffs, summer and winter, four fleets, balanced and uneven starting charge, from one site's load and solar forecast) the plan with the setting Off counted on 34.5 kWh of forced charge and export that the inverters could not deliver, against 2.2 kWh with it On (1.9 kWh with `demand_discharge_sequence` set as well). In many test scenarios (56 of 96) nothing is gained as the plan was already deliverable. Where there is a gain it is typically around 0.7 kWh a day and at most about 5 kWh. The gain is largest in winter, with inverters/batteries of different sizes, with an uneven starting charge (one inverter much emptier than the others), and on Go, Cosy or Flux with Agile export. The setting had nil benefit for identical inverters and the smallest benefit on Agile import due to the 'choppy' nature of an Agile plan. A plan that charges to a low target with low power charge or low power export on can still be left up to a few kWh short.<BR><BR>
  When to use it: this setting helps most when the inverters are different (different battery sizes, reserves, rates or held rates), or are often at different levels of charge, and the plan has a few clear charge and discharge periods a day, as on Octopus Cosy, Go or Flux. It helps least, and can occasionally plan a little worse, when the inverters are well matched and run level, or when the tariff makes the plan charge and discharge many times in a day (for example Agile import with Agile export, or a very cheap overnight rate with Agile export), because the charge/discharge limits are made at the start of each plan cycle and can't follow repeated cycles. In those cases leave it off.

- **demand_discharge_sequence** - Multi-inverter sites with `fleet_power_curves_enable` On only. Default not set. When no battery is being force-exported, the house load is supplied from the batteries, but the inverters don't share it evenly: on some sites one inverter supplies house load first, and the others only take over once that one is empty. If you know that order, set it here and Predbat will allow for it when it works out what the site can deliver in a forced export that is some time away (a long wait gives the house time to run the first inverter down before the export). Each entry has `inverter_num` (the inverter, numbered from 0 as in the other `apps.yaml` lists), `sequence` (0 supplies the house first and the next number takes over once every inverter with the number before is at its reserve) and `weight` (the share of the load taken by each inverter that has the same sequence number, in proportion to the weights; default 100). If an inverter has run out, its share goes to the others with the same sequence number. Inverters you don't list come last and share the rest by their discharge rates. For example, inverter 2 first, then inverters 0 and 1 at a three to one ratio:<BR>

```yaml
demand_discharge_sequence:
  - inverter_num: 2
    sequence: 0
    weight: 100
  - inverter_num: 0
    sequence: 1
    weight: 75
  - inverter_num: 1
    sequence: 1
    weight: 25
```

  The sequence is a best guess: how inverters share a load can vary, so it will never be exact. The plan relies on the fleet total and on knowing whether an inverter is at its reserve, not on the exact split. Setting a sequence only changes the plan when an inverter runs down before the export, so with charging just before each export it makes no difference. It is worked out per slot from the predicted energy load, not the power, so it can't model a second inverter helping with house load above the first one's rate.

- **battery_rate_grid_history_days** - how many days of history the first scan reads (default 28). A long first read bypasses Predbat's history cache, so it does not keep that much history in memory afterwards.
- **battery_rate_grid_scan_days** - how many days each daily scan reads (default 2).

How the grids are learned:

- When Predbat starts it scans up to **battery_rate_grid_history_days** (default 28) days of your history - as much as Home Assistant has kept, as its recorder keeps 10 days unless you change `purge_keep_days` - then once a day the last **battery_rate_grid_scan_days** (default 2) days, more if it has not scanned for longer. A scan whose history read fails is tried again an hour later. Each scan looks for runs of 15 minutes or more where it was **Charging** (or, for the discharge grid, in a forced **Export**) with the rate set to its maximum - for charging the max charge rate (**inverter_limit_charge** when set), for a forced export the max export rate (**inverter_limit_export** when set).
  The first and last 5 minutes of each run are dropped (ramping up and down) and the rest is cut into 5-minute segments, each giving one point: SoC, battery temperature and the rate the battery reached.
- A minute where the battery did not actually charge (or discharge), or a forced export that did not reach the grid (from **grid_power**, when it has history), breaks the run: that is a control failure or the house using the power, not a battery limit.
  An export held back by **export_limit** (the grid export reached it) is still evidence: it shows the battery was not limited by its SoC or temperature, so it records no battery limit. The same goes for a forced export where the battery reached **inverter_limit_export**, which Predbat writes as its discharge rate. Discharge evidence needs **grid_power** history to tell these apart, so without it none is gathered.
  Whether the battery charged or discharged is read from the sign of **battery_power** (negative while charging). If a scan finds no segments, but in 15 or more full-rate minutes, more than it saw going the right way, **battery_power** showed the battery going the other way (discharging during a full-rate charge that drew from the grid, or charging during a forced export that reached it), the log warns that **battery_power** probably has the wrong sign: check **battery_power_invert**.
- A battery temperature reading of exactly 0 is treated as missing (several integrations report a missing reading as 0) and also breaks the run. If your temperature sensor only ever reads 0, or **battery_temperature_history** is not set, the grid has no temperature and is learned as a single SoC curve.
- The points are kept in Predbat's cache for a year, so last winter's cold-weather evidence is still there when the next cold spell arrives. Recent evidence counts for more: a point's weight halves every 90 days.
- The grid is fitted so the rate never rises as SoC rises (charge) or as SoC falls (discharge), and never rises as the temperature falls. A one-off reading that breaks that rule is averaged against its neighbours rather than followed.
  Values are capped at 1.2, as some systems run a little above their rated rate.
- A learned grid is used once it has at least 20 SoC x temperature cells from at least 3 different days. Until then the curves from `apps.yaml` are used, as they are wherever the evidence does not reach.
  Colder than any evidence, the coldest learned row is used, capped by your `battery_temperature_charge_curve` (or discharge curve) if you set one; Predbat never guesses a slower rate than it has seen.
  A grid learned without temperature (no **battery_temperature_history**) is capped by your temperature curve at every temperature.
- With more than one inverter the combined battery is learned from, as Predbat plans them as one (unless `fleet_power_curves_enable` is on, see above, which holds the plan's rates under what each inverter can deliver).
- If you have set **input_number.battery_rate_max_scaling** (or **_discharge**), it is divided out of the evidence, as Predbat applies it on top of the grid.

How the plan uses them:

- For each step of the plan the grid row for that step's forecast battery temperature gives the battery's ceiling at each SoC, in kW (the grid value times your rated rate). A forecast temperature of exactly 0 is treated as missing and uses the 20 degree row of a learned grid. With `fleet_power_curves_enable` on, that ceiling is also held under what the inverters can deliver at that SoC for the step's part of the plan.
- On a path whose maximum is at or below your rated rate (AC charging, forced export) the ceiling is the same number of kW whichever path is used, so a cold battery limited to 1 kW is planned at 1 kW whether charging or exporting.
  On a path above your rated rate (a hybrid inverter's DC charging from PV) a learned grid scales with that path instead, as Predbat only ever sees the battery up to its rated rate; a temperature curve you set in `apps.yaml` stays an absolute limit there too.
  Before the rate grids, a `battery_charge_power_curve` or `battery_discharge_power_curve` was always a fraction of whichever maximum the path used, so on a path whose maximum differs from the rated rate the planned rate can now differ slightly.
- A rate below the ceiling is never scaled down.

### Checking the grids

Predbat publishes one binary sensor per grid:

- **binary_sensor.predbat_battery_charge_rate_grid**
- **binary_sensor.predbat_battery_discharge_rate_grid**

Each is **on** while a grid learned from your battery's history is in use, and **off** while your `apps.yaml` curves (or the full rated rate) are used. The attributes give:

- **source** - `learned`, `manual` (from your `apps.yaml` curves) or `default` (no curve set)
- **auto** - whether learning is on (**battery_rate_grid_auto**)
- **cells**, **segments** and **days** - how much evidence the learned grid has
- **temperature_range** - the coldest and warmest degree with evidence
- **updated** - when the learned grid last changed, and **last_scan** - when the history was last scanned
- **table** - the grid in use at every 10% SoC and 5 degrees

The **Curves** page in the web interface (Charts, then Curves) shows the status of both grids, each grid in 3D with the evidence from the last 90 days as dots, and a short table of each.

## Battery charge/discharge curves

These optional curves describe your battery in `apps.yaml`. With **battery_rate_grid_auto** on (the default) they are the fallback where the learned grids have no evidence;
with it off they are what Predbat plans with. Setting a curve no longer turns learning off.

- **battery_charge_power_curve** - a tail-off in charging at high SoC%.

Enter the charging curve as a series of steps of % of max charge rate for each SoC percentage.
The percentage steps can either be expressed as an integer number (e.g. 97) or as a string (e.g. "97"); the Percent symbol is not required (see example curve below).
A SoC percentage the curve does not set is full rate. **auto** (or leaving it unset) means no curve.

Modelling the charge curve becomes important if you have limited charging slots (e.g. only a few hours a night) or you wish to make accurate use of the
[low power charging mode](customisation.md#inverter-control-options) (**switch.predbat_set_charge_low_power**).
The YouTube video [charging curve and low power charging](https://youtu.be/L2vY_Vj6pQg) explains how the curve works.

If you pasted a curve logged by a Predbat version before the fix for [#6183](https://github.com/springfall2008/batpred/issues/6183) and you use **soc_percent** with a **battery_scaling** below 1.0,
it tapers too early (at battery_scaling 0.95, a taper that really starts at 91% was logged from about 87%): remove it and let the charge grid be learned.

Example charging curve from a GivEnergy 9.5kWh battery with the latest firmware and Gen 1 inverter:

```yaml
  battery_charge_power_curve:
    91 : 0.91
    92 : 0.81
    93 : 0.71
    94 : 0.62
    95 : 0.52
    96 : 0.43
    97 : 0.33
    98 : 0.24
    99 : 0.24
    100 : 0.24
```

- **battery_discharge_power_curve** - a tail-off in discharging at low SoC%, entered the same way as a series of steps of % of max discharge rate for each SoC percentage.

- **battery_charge_power_curve_default** / **battery_discharge_power_curve_default** - used in place of the curve above when that curve is not set.

Example:

```yaml
  battery_discharge_power_curve_default:
    10 : 0.85
    9 : 0.75
    8 : 0.65
    7 : 0.55
    6 : 0.45
    5 : 0.35
    4 : 0.25
    3 : 0.15
    2 : 0.10
    1 : 0.05
```

For Predbat to learn the grids it needs historical Home Assistant data for **status**, **charge_rate** (and **discharge_rate**), **battery_power** (one per inverter, or a [site-wide sensor on the first](#power-data)) and **soc_percent** or **soc_kw**,
plus **battery_temperature_history** for the temperature dimension and **grid_power** to spot exports that did not reach the grid.
If you have a GivEnergy inverter controlled through [GivTCP's REST API](#rest-interface-inverter-control) with `givtcp_automatic` on (the default),
Predbat points these at its own `predbat_givtcp_<n>_*` entities, which Home Assistant records, so there is nothing to add.
With `givtcp_automatic: false` set them in `apps.yaml` yourself, e.g. for the first inverter:

```yaml
  charge_rate:
    - number.predbat_givtcp_0_charge_rate
  discharge_rate:
    - number.predbat_givtcp_0_discharge_rate
  battery_power:
    - sensor.predbat_givtcp_0_battery_power
  soc_kw:
    - sensor.predbat_givtcp_0_soc_kw
```

## Battery temperature curves

Your battery's maximum charge and discharge rate can be impacted by cold weather. The rate grids learn this from your history when **battery_temperature_history** is set;
you can also describe it in `apps.yaml`, as the fallback where there is no evidence (or what Predbat plans with when **battery_rate_grid_auto** is off).

- You must make sure battery_temperature is defined (one per inverter).
- Set **battery_temperature_history** to a sensor with history, this will be used to predict future temperatures based on past changes.
  With more than one inverter you can give a list of sensors, one per battery: Predbat plans with their average, minute by minute,
  leaving out any that read exactly 0 (a missing reading), and the rate grids learn from the same average
- Set **battery_temperature_charge_curve** to define the maximum charge rate in C which is a percentage of your battery capacity.
- Set **battery_temperature_discharge_curve** to define the maximum discharge rate in C which is a percentage of your battery capacity.

**GivTCP users:** GivTCP 3.6.13 renamed the battery stack temperature sensor from `sensor.givtcp_battery_stack_1_bms_temperature`
to `sensor.givtcp_battery_stack_1_battery_temperature`, and the old sensor now reads 0. If your `apps.yaml` still uses the old name,
Predbat predicts your battery at 0 °C and plans charging and discharging at the 0 °C rates in your temperature curves.
Check the sensor in Home Assistant and update **battery_temperature** and **battery_temperature_history** to the new name.
Predbat warns once (in the log and on its status) when the temperature history has read 0 for the last 24 hours.

If you control your inverter through Predbat's [GivTCP REST interface](#rest-interface-inverter-control) with **givtcp_automatic**
left on, you do not need to set either: Predbat points **battery_temperature** and **battery_temperature_history** at its own
`sensor.predbat_givtcp_<n>_battery_temperature`, read straight from GivTCP, and overrides any sensor you name for them.

An example for GivEnergy Gen2 battery is below.

*Note* You must adjust the curve for your system.
Degrees from -20 to 30 can be set; a reading warmer than 30 uses 30. A positive degree the curve does not set uses the 20 entry (or full rate if there is no 20 entry),
and gaps below 0 will use 0 degrees, or the coldest degree the curve sets if it has no 0 entry. Do not leave gaps in the curve between 20 and 0.
A reading of exactly 0 is treated as possibly missing (several integrations report a missing temperature as 0) and uses the 0 entry, or full rate if there is none;
any other reading between -1 and 1 degrees uses the 1 (or -1) degree entry, and if that is not set, the 0 entry (or the coldest degree set) as for any reading below 1 degree.

```yaml
  # Battery temperature charge adjustment curve
  # Specific in C which is a multiple of the battery capacity
  # e.g. 0.33 C is 33% of the battery capacity
  # values unspecified will be assumed to be 1.0 hence rate is capped by the max charge rate
  battery_temperature_history: sensor.givtcp_battery_stack_1_battery_temperature
  battery_temperature_charge_curve:
    20: 0.50
    19: 0.33
    18: 0.33
    17: 0.33
    16: 0.33
    15: 0.33
    14: 0.33
    13: 0.33
    12: 0.33
    11: 0.33
    10: 0.25
    9: 0.25
    8: 0.25
    7: 0.25
    6: 0.25
    5: 0.25
    4: 0.25
    3: 0.25
    2: 0.25
    1: 0.15
    0: 0.00
```

`battery_temperature_charge_curve_auto` has been replaced by the rate grids, which learn the charge and discharge rate by SoC and temperature together; remove it from `apps.yaml`.

## Weather Alert System

Predbat can take data directly from the Meteo-Alarm feed and use it to trigger keeping your battery charged so you have power in the event of a power cut.

Please look at the [Meteo Alarm](https://meteoalarm.org/) for more details. The `apps.yaml` must be configured to select the URL for your country and the events you want Predbat to retain your battery level for.``

```yaml
  # Alert feeds - customise to your country, the alert types, severity and keep value
  # Customise to your needs, delete the ones you don't want to trigger on - e.g. remove Amber, Moderate and Possible.
  alerts:
    url: "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-united-kingdom"
    event: "(Amber|Yellow|Orange|Red).*(Wind|Snow|Fog|Rain|Thunderstorm|Avalanche|Frost|Heat|Coastal event|Flood|Forestfire|Ice|Low temperature|Storm|Tornado|Tsunami|Volcano|Wildfire)"
    severity: "Moderate|Severe|Extreme"
    certainty: "Possible|Likely|Expected"
    keep: 40
```

The event severity and certainty are all regular expressions and can be set to one or multiple values using regular expression syntax. Any unset values are ignored.

Your location (from Home Assistant) is used to filter alerts that apply only to your area. If this does not work or if you want to change the location,
you can also set **latitude** and **longitude** in the alerts section of the `apps.yaml`.

Events that match the given criteria will try to keep your battery at the percentage level specified by keep (default 100%) during the entire event period.
This works by using a much stronger version of best_soc_keep but only for that time period.

Your Predbat status will also have [Alert] in it during the alert time period and the triangle alert symbol will show on your HTML plan for the time period of the alert.

Predbat records details of any weather alerts in the entity **sensor.predbat_alertfeed_status** which has a state value of the textual description of the alert.  The entity has two attributes:

- **keep** - set to the SoC keep percentage figure specified in `apps.yaml` (or the default 100) during the alert time period so can be used in an automation trigger if you want to take additional actions in Home Assistant
- **alerts** - set to a list of dictionaries of details of any current or future alert events that match your alert criteria in `apps.yaml`.  Each list entry contains event severity, certainty, urgency, area, time period, title, etc.

![image](https://github.com/user-attachments/assets/4d1e0a59-c6f8-4fb1-9c89-51aedfa77755)

## Triggers

- **export_triggers** - The export trigger feature is useful to help trigger your own automation based on Predbat predicting in the plan
that you will have spare solar energy that would be exported - this could happen if the battery is full or there is more predicted solar generation than can be charged into the battery.
You can use the trigger in an automation, for example, you could turn on an immersion heater or the washing machine to consume the excess solar power.

The triggers count export energy until the next active charge slot only.

For each trigger give a name, the minutes of export needed, and the energy required in that time.

Multiple triggers can be enabled by Predbat at once so in total you could use too much energy if multiple triggered automations all run.

Each trigger specified in `apps.yaml` will create a Home Assistant entity called 'binary_sensor.predbat_export_trigger_*name*'
which will be turned on when the predicted trigger conditions are valid.
Connect this binary sensor to your automation to start whatever you want to trigger.

Set the name for each trigger, the number of minutes of solar export you need, and the amount of energy in kWh you will need available during that period in apps.yaml:

For example:

```yaml
  export_triggers:
    - name: "large"
      minutes: 60
      energy: 1.0
    - name: "small"
      minutes: 15
      energy: 0.25
```

**Note:** Predbat will set an export trigger to On if in the plan it predicts that there will be more than the specified amount of excess solar energy over the specified time.<BR>
In the example above, the 'large' trigger will be set to On for the 1-hour period where Predbat predicts that there will be a *total* of 1kWh of excess solar generation *over that period*.
For clarity the trigger is not set based on actual excess solar generation or export.<BR>
It should also be recognised that this prediction could be wrong; there could be less solar generation or more house load than was predicted in the plan.

If you wish to trigger activities based on Predbat charging or discharging the battery rather than spare solar energy you can instead use the following binary sensors in Home Assistant:

- **binary_sensor.predbat_charging** - Will be `On` when the home battery is inside a charge slot (either being charged or being held at a level).
Note that this does include charge freeze slots where the discharge rate is set to zero without charging the battery.

- **binary_sensor.predbat_exporting** - Will be `On` when the home battery is inside a force discharge slot. This does not include
discharge freeze slots where the charge rate is set to zero to export excess solar only.

## Understanding how days_previous works

As described earlier, **days_previous** is a list of the previous days of historical house load that are averaged together to predict your future daily load.

e.g., if you want the average of the same day for the last 2 weeks:

```yaml
  days_previous:
    - 7
    - 14
```

This section describes in more detail how days_previous is used by Predbat in creating the future battery plan, and gives some worked examples and a 'gotcha' to be aware of.

When Predbat forecasts future home demand it counts backwards the days_previous number of days to find the appropriate historical home consumption.
This is best explained through a worked example:

In this example, days_previous is set to use history from 2 days ago:

```yaml
  days_previous:
    - 2
```

If right now today it's Monday 3:15pm and Predbat is predicting the forward plan for the next 48 hours:

- For tomorrow's (Tuesday) 9am slot, Predbat will look backwards 2 days from Tuesday so will use the historical home consumption from Sunday 9am
as being the predicted load for Tuesday 9am.
- For the day after (Wednesday) 9am slot, Predbat again looks backwards 2 days from that day, so will use historical home consumption from Monday 9am as being the Wednesday 9am prediction.

This pattern of counting backwards days_previous days to find the appropriate time slot to load historical home consumption from
requires Predbat to operate some additional special processing if days_previous is set to a low value or forecast_hours to a high value.

Extending the previous example but this time days_previous is set to use history from just the previous day:

```yaml
  days_previous:
    - 1
```

Today it's still Monday 3:15pm and Predbat is predicting the forward plan for the next 48 hours:

- For tomorrow's (Tuesday) 9am slot, Predbat will look backwards 1 day from Tuesday so will use the historical home consumption from today's (Monday) 9am
as being the predicted load for Tuesday 9am.
- For the day after (Wednesday) 9am slot, Predbat again looks backwards 1 day from that day,
so looks for historical home consumption from Tuesday 9am as being the Wednesday 9am prediction,
but of course, it's still Monday, and Tuesday hasn't happened yet so we can't know what that historical consumption was!<BR>
What Predbat does in this circumstance is to subtract a further day from days_previous and for Wednesday 9am's prediction, it will therefore use the historical load from Monday 9am.

This issue of finding future historical load only occurs when days_previous is set to 1 and Predbat is forecasting more than 24 hours from 'now'.
So to highlight this with some edge cases, today is still Monday 3:15pm, days_previous is still set to '1' and in the forward plan:

- For tomorrow's (Tuesday) 2:30pm slot, Predbat looks backwards 1 day from Tuesday and takes the historical home consumption from today's (Monday) 2:30pm slot.
- For tomorrow's (Tuesday) 3:00pm slot, Predbat looks backwards 1 day and takes the historical load from today's (Monday) 3:00pm slot - which we are only part way through
so only 15 minutes of load will be predicted for tomorrow 3pm.
- For tomorrow's (Tuesday) 3:30pm slot, Predbat looks backwards 1 day but the 3:30pm slot today hasn't yet occurred so Predbat will take the historical load from the prior day
and has to use Sunday's 3:30pm load for tomorrow's prediction.
- Ditto the predicted load for tomorrow's (Tuesday) 4:00pm slot comes from Sunday 4pm.

As today rolls forward and Predbat keeps on updating the forward plan each time it runs, the prediction will be updated with the correct previous_day history as and when it exists.

It's recommended therefore that days_previous isn't set to 1, or if it is, that you understand the way this has to work and the consequences.
If you want to set days_previous to take an average of the house load over all the days of the last week it's suggested that it be set as:

```yaml
  days_previous:
    - 2
    - 3
    - 4
    - 5
    - 6
    - 7
    - 8
```

## Use the modern interface

Both web interfaces are always available. Use **Try the new interface** or **Classic interface** in the menu to switch; your browser remembers your choice. The `web_ui` setting is no longer needed. See [Use the modern interface](web-interface.md#use-the-modern-interface) for the optional EV and ASHP entities used by Overview.
