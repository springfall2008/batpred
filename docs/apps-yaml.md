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

The GivEnergy GivTCP template will be installed by default. It is set up for [GivTCP's REST API](apps-yaml-inverter.md#rest-interface-inverter-control), from which Predbat configures your inverter itself.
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

### currency_code

Optional. The [ISO 4217 code](https://en.wikipedia.org/wiki/ISO_4217) for your currency, e.g. GBP, EUR or SEK.
The web interface uses it to show money the way your browser's language expects, with the symbol in the right place and the right separators, e.g. `1 234,56 kr` rather than `kr1234.56`.
By default Predbat uses the currency set in Home Assistant under **Settings > System > General** (read once, so restart Predbat after changing it there), so you only need this if you run Predbat without Home Assistant or want a different currency.
The code is only used when its symbol matches the first entry of `currency_symbols` (for example GBP with `£`, SEK with `kr`); otherwise money is shown with your symbols as before.
If `currency_code` isn't a three-letter code, Predbat logs a warning and ignores it, using Home Assistant's currency if there is one.
Without a code, money is shown with your `currency_symbols` as before. Rates per kWh always use your minor-unit symbol.

```yaml
  currency_code: SEK
```

### currency_scale

Optional, default 1. Predbat plans in your minor currency unit (pence, cents, øre, haléř...), and the ranges of its money settings,
such as **input_number.predbat_metric_min_improvement_export**, were chosen in pence.
If your minor unit is worth much less than a penny the top of those ranges can be too small to be a useful threshold,
e.g. the 50 limit on the metric_min_improvement settings is only 0.50 CZK.
When the factor is above 1, each edit step of a monetary control is one local minor unit. Existing fractional amounts
within the configured range retain their precision.

Set `currency_scale` to roughly how many of your minor units make one penny, and the minimum and maximum of every setting measured in your minor unit
(the `p`, `p/kWh` and `p/kg` settings) is multiplied by it when Predbat starts, e.g. for Czech koruna (about 29 haléř to the penny):

```yaml
  currency_scale: 29
```

The defaults and the values you have already set stay as they are, so you still need to raise the thresholds yourself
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

**web_bind** selects the network address on which the web server listens. It defaults to `0.0.0.0` (all IPv4 interfaces) for compatibility. Set `web_bind: "127.0.0.1"` for access only from the same host, or use a specific private interface address. This restricts network reachability; it does not add authentication. Home Assistant ingress must be able to reach the selected address, so keep the default for the app unless you have verified its ingress networking. Restart Predbat after changing this setting.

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
- The login stops unauthenticated access, such as other devices on your network or a vulnerability scanner. Once you have logged in your browser re-sends the credentials automatically, but Predbat refuses a change a browser sends on behalf of another site (cross-site request forgery), using the `Sec-Fetch-Site` header that current browsers send. Older browsers and a proxy that strips that header are not covered.
- If only one of the two is set then every protected page is refused until you set the other.
- Leave both unset (the default) for no login, which is what you need when using Predbat through Home Assistant ingress or behind your own authentication proxy.
- The `/api/ping`, `/api/status`, `/api/state` (read), `/api/log`, `/api/entities` and `/metrics` data endpoints are not protected, nor is the `/images` route.
- With or without a login, a change a current browser sends from any other origin, including another port or subdomain of the same site, is refused.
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
- With less than an hour recorded, the [base load](apps-yaml-advanced.md#base-load) is used.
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

## apps.yaml: inverter settings

<a id="inverter-information"></a>
<a id="givenergy-cloud-direct"></a>
<a id="solax-cloud-direct"></a>
<a id="solax-cloud-setup"></a>
<a id="multi-inverter-multi-plant-setup"></a>
<a id="supported-inverter-types-solax-cloud"></a>
<a id="troubleshooting-solax-cloud"></a>
<a id="solis-cloud-api"></a>
<a id="solis-cloud-configuration"></a>
<a id="important-notes-solis"></a>
<a id="automatic-configuration-solis_automatic-true"></a>
<a id="manual-configuration-solis_automatic-false"></a>
<a id="supported-inverter-types-solis-cloud"></a>
<a id="troubleshooting-solis-cloud"></a>
<a id="deye-cloud-api"></a>
<a id="deye-cloud-configuration"></a>
<a id="sunsynk-cloud-api"></a>
<a id="sunsynk-cloud-configuration"></a>
<a id="alphaess-cloud-api"></a>
<a id="alphaess-cannot-be-used-to-control-export"></a>
<a id="alphaess-cloud-configuration"></a>
<a id="growatt-cloud-openapi"></a>
<a id="fox-cloud-api"></a>
<a id="num_inverters"></a>
<a id="inverter_type"></a>
<a id="inverter_hybrid_override"></a>
<a id="geserial"></a>
<a id="inverter-control-configurations"></a>
<a id="inverter_limit"></a>
<a id="pv_ac_limit"></a>
<a id="export_limit"></a>
<a id="site_import_limit"></a>
<a id="battery_export_permitted"></a>
<a id="inverter_limit_charge-and-inverter_limit_discharge"></a>
<a id="inverter_limit_export"></a>
<a id="inverter_limit_charge_dc"></a>
<a id="inverter_can_charge_during_export"></a>
<a id="inverter_freeze_export_discharge_rate"></a>
<a id="controlling-the-inverter"></a>
<a id="home-assistant-entity-inverter-control"></a>
<a id="chargedischarge-rate"></a>
<a id="battery-information"></a>
<a id="power-data"></a>
<a id="battery-soc"></a>
<a id="inverter-info"></a>
<a id="schedule"></a>
<a id="rest-interface-inverter-control"></a>
<a id="service-api"></a>
<a id="mqtt-api"></a>
<a id="set-reserve"></a>
<a id="set-target-soc"></a>
<a id="set-charge-rate"></a>
<a id="set-discharge-rate"></a>
<a id="set-charge"></a>
<a id="set-discharge"></a>
<a id="set-auto"></a>
<a id="balance-inverters"></a>

These sections have moved to their own page, [apps.yaml: inverter settings](apps-yaml-inverter.md):

- [Inverter information](apps-yaml-inverter.md#inverter-information)
- [Inverter control configurations](apps-yaml-inverter.md#inverter-control-configurations)
- [Controlling the Inverter](apps-yaml-inverter.md#controlling-the-inverter)
- [Balance Inverters](apps-yaml-inverter.md#balance-inverters)

## Historical data

Predbat can either get historical data (house load, import, export and PV generation) directly from GivTCP or it can obtain it from the GivEnergy cloud.
Unless you have a specific reason to not use the GivTCP data (e.g. you've lost your GivTCP data), its recommended to use GivTCP.

### Data from Home Assistant

If a component configures your inverter automatically, such as [givtcp_rest](apps-yaml-inverter.md#rest-interface-inverter-control) or [ge_cloud_automatic](apps-yaml-inverter.md#givenergy-cloud-direct), these entries are set for you;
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

See [Workarounds](apps-yaml-advanced.md#workarounds) on the advanced settings page for settings to scale these if required.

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

See [Load filtering warning in the FAQ](faq.md#why-does-predbat-warn-about-periods-of-zero-load-with-power-data).

## iBoost energy

- **iboost_energy_today** - Set to a sensor which tracks the amount of energy sent to your solar diverter, which can also be used to subtract from your historical load
for more accurate predictions.

The iboost energy sensor should reset to zero each day so if your source sensor doesn't, then its recommended to wrap it in a utility meter and configure Predbat to use the utility meter.

- **iboost_forecast** - Optionally set to one or more sensors holding a hot water demand forecast, each pointing to a sensor and attribute in the same
data format as [load_forecast](apps-yaml-forecasts.md#load-forecast) (either a dictionary of timestamps and energy data, or a list of 'last_updated' timestamps and 'energy' values).
The series must be cumulative kWh: Predbat takes the positive delta of the series in each plan interval as the demand for that interval, so dips in the series are ignored.
When set, the [smart iBoost planner](customisation.md#iboost-demand-forecast) heats ahead of each forecast draw instead of spreading the daily energy budget over the cheapest slots;
note that **input_number.predbat_iboost_smart_min_length** does not apply to forecast-driven slots.

```yaml
  iboost_forecast:
    - sensor.hot_water_demand_forecast$results
```

- **iboost_forecast_scaling** - Multiplier applied to the demand forecast series, the default is 1.0. Use this to convert a series which isn't in kWh,
e.g. set to 0.11 for a forecast in percent of an 11 kWh tank.

- **iboost_tank_soc** - Optionally set to a sensor reporting the percentage of usable stored energy currently in the hot water tank.
When set, the demand forecast planner only heats the shortfall between the forecast demand and the energy already stored; when not set the whole forecast is provisioned.

## Excluding other loads

- **load_exclude_energy** - Loads other than your EV charger that Predbat should take out of your historical house load, so that its load forecast leaves them out.
Give each load a name of your choosing and a daily incrementing kWh sensor for it: the same kind of sensor **car_charging_energy** needs,
which [increments through the day and resets to zero only at midnight](car-charging.md#filtering-car-charging-energy-from-house-load).

Use it for a load whose history does not predict when it will next run, or that something else already forecasts:
a heat pump whose load [Predheat](predheat.md#exclude-heat-pump-load) or **load_forecast** adds, a hot water tank you sometimes heat on gas and sometimes on electricity, a kiln.
Predbat removes these loads whatever **switch.predbat_car_charging_hold** is set to, and applies them to the [ML load forecast](load-ml.md) too.
Dynamic load adjustment also leaves them out when it checks whether the last five minutes' load was high enough to raise the forecast.
**predbat.load_energy_last_period** still shows the measured load, with the share these loads took in its **excluded** attribute.

```yaml
  load_exclude_energy:
    heat_pump: sensor.ashp_energy_today
    hot_water: sensor.mixergy_ID_energy
```

List each sensor in only one place. A sensor also in **car_charging_energy** or **iboost_energy_today** is removed once, through that setting while it is in use, and Predbat logs a note. For a solar diverter, use **iboost_energy_today** instead.

### Do I need to set load_exclude_energy?

- **You listed other loads in car_charging_energy**, as earlier versions of these docs suggested: move them to **load_exclude_energy** and leave only your EV chargers in **car_charging_energy**.
    - If one of Predbat's charger integrations sets **car_charging_energy** for you (myenergi, Wallbox, Hypervolt, GivEnergy EV chargers, AlphaESS, Sigenergy or a GivEnergy Gateway OCPP charger), it replaces your whole list
      with its own chargers (the entries of a [car you wire up by hand](car-charging.md#configure-appsyaml-for-your-car-charging) are kept), so **those other loads are not being removed at the moment**. Predbat logs a warning naming them.
      (Ohme and Sigenergy leave a list you set alone when no other integration sets up a charger for you.)
    - Otherwise they are still removed for now, but only while **switch.predbat_car_charging_hold** is On, and Predbat logs a message when the list is longer than **num_cars**.
      With more than one car, an entry in a car's place in the list is also read as that car's charger when Predbat [tracks the car's charge itself](car-charging.md#predbat-led-charging),
      so a heat pump there would be counted as charging the car.
- **car_charging_energy only lists your EV chargers, or is set for you**: there is nothing to do.
- **You don't want to exclude any loads**: there is nothing to do.

## apps.yaml: forecasts and rates

<a id="solar-forecast"></a>
<a id="solcast-solar-forecast"></a>
<a id="pv_array_kwp"></a>
<a id="forecastsolar-solar-forecast"></a>
<a id="open-meteo-backup-for-forecastsolar"></a>
<a id="using-open-meteo-as-the-primary-source"></a>
<a id="open-meteo-solar-forecast"></a>
<a id="energy-rates"></a>
<a id="energy-comparison"></a>
<a id="load-forecast"></a>
<a id="additional-house-load-forecast"></a>
<a id="pv-calibration"></a>

These sections have moved to their own page, [apps.yaml: forecasts and rates](apps-yaml-forecasts.md):

- [Solar Forecast](apps-yaml-forecasts.md#solar-forecast)
- [Open-Meteo Solar Forecast](apps-yaml-forecasts.md#open-meteo-solar-forecast)
- [Energy Rates](apps-yaml-forecasts.md#energy-rates)
- [Energy Comparison](apps-yaml-forecasts.md#energy-comparison)
- [Load Forecast](apps-yaml-forecasts.md#load-forecast)
- [Additional House Load Forecast](apps-yaml-forecasts.md#additional-house-load-forecast)
- [PV calibration](apps-yaml-forecasts.md#pv-calibration)

## Car Charging Integration

Predbat can include electric vehicle charging in its plan and manage the battery activity so that the battery isn't discharged into your car when the car is charging
(although you can override this if you wish by setting the **switch.predbat_car_charging_from_battery** to On in Home Assistant).

If your EV charger is wired **outside** the inverter's CT clamp (i.e. the inverter cannot see the car charging as part of house load),
set **switch.predbat_car_energy_reported_load** to Off in Home Assistant. Predbat will automatically adjust its behaviour accordingly.

Details of configuring `apps.yaml` for EV charging are described in [Configure apps.yaml for your car charging](car-charging.md#configure-appsyaml-for-your-car-charging), and a list of these configuration items is included below for completeness:

- **num_cars** number of cars you want Predbat to plan for. Ohme, GivEnergy Gateway, GivEnergy Cloud, Hypervolt, myenergi Zappi and Wallbox chargers are counted for you (discovery manages **num_cars**), so a value you set here is a minimum: it is raised when there are more chargers, and never lowered. Left out, it is 0 until a car or charger is found, and 1 when a car setting such as **car_charging_planned** or **octopus_intelligent_slot** is set to a sensor. Set it for a car you wire up by hand (see [car charging](car-charging.md#configure-appsyaml-for-your-car-charging))
- **car_names** - Optional display names for cars in the modern Overview EV card, in the same order as other car settings. Empty or missing names use numbered labels counting from `Car 1`; Predbat's car entities count from 0, so `Car 2` is car 1.
- **car_charging_exclusive** for multiple EV's to indicate if they can be charged independently or not
- **car_charging_plan_enable** - Set to False to stop Predbat planning car charging (see [car charging documentation](car-charging.md#turning-off-predbats-car-planning))
- **car_energy_reported_load** - Set to False if your EV charger is wired outside the inverter's CT clamp (see [car charging documentation](car-charging.md#filtering-car-charging-energy-from-house-load))
- **car_charging_energy** - Energy consumed by your EV charger
- **car_charging_power** - Live power drawn by your EV charger, used for display only
- **car_charging_power_invert** - Set to `true` if your **car_charging_power** sensor reads negative while charging; with several chargers, a list with one entry per sensor (see [car charging documentation](car-charging.md#filtering-car-charging-energy-from-house-load))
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
- **car_charging_plugged** - Optional, indicates only whether your EV is plugged in, even after its charge has finished. Used to reset the manual car SoC when the car is unplugged, and by the modern Overview's **Only display car when plugged in** option; **car_charging_planned** is not used for this, as many chargers turn it off when a charge finishes.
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
automatically set **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now**
from your Zappis and **iboost_energy_today** from your first Eddi, so those keys need no `apps.yaml` entries of your own (a **car_charging_now** you set yourself is kept).
Everything else about your car setup — **car_charging_battery_size**, **car_charging_limit**, **car_charging_soc** and **car_charging_planned_response** — still comes from `apps.yaml` as usual.

Predbat also raises **num_cars** to the number of chargers, so a Zappi gets a car and car planning starts, even where `apps.yaml` sets **num_cars** to 0.
If you do not want Predbat to plan a car for your Zappi, set `myenergi_automatic_zappi` to `false`.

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
- **myenergi_automatic** - Set to `false` to stop Predbat adding your Zappis as cars (which sets the car settings above and raises **num_cars**) and wiring your Eddi into **iboost_energy_today** automatically (default: `true`)
- **myenergi_automatic_zappi** - Set to `false` to wire only the Eddi half of the automatic configuration, leaving your Zappis out of the car settings above and **num_cars** (default: `true`). This is what to use if you have an Eddi but charge your car with a different make of charger - turning **myenergi_automatic** off instead would drop the **iboost_energy_today** wiring too
- **myenergi_automatic_eddi** - Set to `false` to wire only the Zappi half of the automatic configuration, leaving your Eddi out of **iboost_energy_today** (default: `true`). This is what to use if your hot water diversion is handled elsewhere but you still want your Zappis wired as cars
- **myenergi_enable_controls** - Set to `false` for monitor-only operation (default: `true`)
- **myenergi_poll_seconds** - Poll interval in seconds, rounded to the nearest whole multiple of 60, minimum 60 and maximum 1800 (default: `60`)
- **myenergi_zappi_control** - Lets Predbat drive your Zappi from its car charging plan: Fast inside a planned charging window, Stopped outside one (default: `false`). Leave it off to keep Eco/Eco+ solar diversion between charging windows. Needs **myenergi_automatic**, **myenergi_automatic_zappi** and **myenergi_enable_controls**, since it is automatic configuration that maps each Zappi to a car. A `switch.predbat_myenergi_zappi_control` entity appears when control is on, on by default, so you can hand the Zappi back without editing apps.yaml; releasing restores the mode the Zappi had before Predbat took over, or Eco+ when nothing was saved. Note the manual boost switch will refuse while control is on, as myenergi only accepts a boost in Eco or Eco+.

The component only starts when at least one of `myenergi_api_key`, `myenergi_key` or `myenergi_token_hash` is set. That test is a plain any-of and does not look at `myenergi_auth_method`, so a credential belonging to the transport you did not select still starts the component — it then logs which setting is missing rather than failing silently.

See [Components - myenergi](components-chargers.md#myenergi-myenergi) for the full list of published entities, the boost controls, and a known limitation around very short charging or diversion sessions.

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

Before enabling this, read the [chat component's security note](components-ai.md#security-note-chat): the web interface has no login unless you set [web_username and web_password](#web-interface), tool results (including log lines and configuration) are sent to whichever provider you have configured and on to whoever serves the model you choose, and a deleted conversation's stored copy is not removed immediately - it stays on disk until it expires.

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

See [Components - AI Chat Agent](components-ai.md#ai-chat-agent-chat) for the full tool list and [the Chat tab](web-interface.md#chat-view) for how to use it.

## apps.yaml: advanced settings

<a id="watch-list-automatically-start-predbat-execution"></a>
<a id="config-validation-retries"></a>
<a id="workarounds"></a>
<a id="base-load"></a>
<a id="clock-skew"></a>
<a id="battery-size-scaling"></a>
<a id="import-export-scaling"></a>
<a id="inverter-rate-minimum"></a>
<a id="inverter-reserve-maximum"></a>
<a id="savings-max-charge-slots"></a>
<a id="automatic-restarts"></a>
<a id="battery-rate-grids"></a>
<a id="checking-the-grids"></a>
<a id="battery-chargedischarge-curves"></a>
<a id="battery-temperature-curves"></a>
<a id="weather-alert-system"></a>
<a id="triggers"></a>

These sections have moved to their own page, [apps.yaml: advanced settings](apps-yaml-advanced.md):

- [Watch List - automatically start Predbat execution](apps-yaml-advanced.md#watch-list-automatically-start-predbat-execution)
- [Config validation retries](apps-yaml-advanced.md#config-validation-retries)
- [Workarounds](apps-yaml-advanced.md#workarounds)
- [Automatic restarts](apps-yaml-advanced.md#automatic-restarts)
- [Battery rate grids](apps-yaml-advanced.md#battery-rate-grids)
- [Battery charge/discharge curves](apps-yaml-advanced.md#battery-chargedischarge-curves)
- [Battery temperature curves](apps-yaml-advanced.md#battery-temperature-curves)
- [Weather Alert System](apps-yaml-advanced.md#weather-alert-system)
- [Triggers](apps-yaml-advanced.md#triggers)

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

The modern interface is the default. The classic interface is still available from **Classic interface** in the menu, but will be removed in a future release. Your browser remembers your choice. The `web_ui` setting is no longer needed. See [Use the modern interface](web-interface.md#use-the-modern-interface) for the optional EV and heat-pump entities used by Overview.
