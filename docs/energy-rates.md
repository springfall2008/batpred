# Energy rates

Predbat needs to know what your Import and (optionally) Export rates are so it can plan the optimal way to use your battery.
Your Import and Export rates can be simple flat rates,
more complex time-of-day tariffs (e.g. Economy 7, Octopus Flux),
or daily/half-hourly/quarter-hour rates that track electricity market prices (e.g. Octopus Agile or Tracker).

Energy rates are all configured in the `apps.yaml` file that's stored in a directory name that depends on [what type of Predbat installation method you have used](apps-yaml.md#appsyaml-settings).

You will need to use a file editor within Home Assistant (e.g. either the File editor or Studio Code Server apps)
to edit this file - see [editing configuration files within Home Assistant](install.md#editing-configuration-files-in-home-assistant) if you need to install an editor.

There are a number of different ways of configuring your Energy rates in `apps.yaml`:

- [Octopus Energy Direct](#octopus-energy-direct), Predbat directly connecting to your Octopus account
- [Octopus Energy Integration](#octopus-energy-home-assistant-integration), Predbat getting Octopus rates from the Octopus Energy integration
- [Octopus Rates URL's](#octopus-rates-url), configuring Predbat to directly use the correct URL's for your Octopus tariff (not recommended as can stop working when you change tariff)
- [Kraken component](#kraken-integration-for-edf-or-eonnext), Predbat getting rates directly from Kraken for EDF or Eon.Next customers
- [Energidataservice Integration](#energidataservice-integration), Predbat getting rates from the Energidataservice integration
- [Strømligning Integration](#stromligning-integration), Predbat getting rates from the Strømligning integration
- [Spot rates](#other-energy-spot-rate-sensor-integrations), Predbat retrieves spot rates from correctly formatted import and export rate sensors
- [Manually defining your rates and time periods](#rate-bands-to-manually-configure-energy-rates).

At least one of these methods must be used to define your import and export rates. If you don't then Predbat will assume zero for your energy rates.

## Plan Interval

By default Predbat will plan and execute its plan based upon 30 minute time intervals. Energy rates need to be provided that align to :30 and :00 minutes past the hour.

If your energy provider prices on the basis of smaller (or larger) intervals then the 30 minute interval duration can be overwritten by setting in `apps.yaml`:

```yaml
  plan_interval_minutes: duration
```

## Which rate source is used

If more than one import rate source is configured, Predbat uses the first of these (in order) that is set:
`rates_import_octopus_url`, `metric_octopus_import`, `metric_spot_import`, `metric_energidataservice_import`, `metric_stromligning_import_today`/`_tomorrow`, then `rates_import`.
Export follows the same order with the `export` names.
If you configure both `metric_octopus_*` and `metric_spot_*`, the `metric_octopus_*` entry is used and a warning is logged.

`metric_octopus_*` is meant for the Octopus Energy integration or Predbat's Octopus / Kraken components. Supplying `raw_today` / `raw_tomorrow` rates through it still works but is **deprecated**
(Predbat logs a one-off warning): please move those entries to [`metric_spot_import` / `metric_spot_export`](#other-energy-spot-rate-sensor-integrations).

The Predbat Octopus and Kraken (EDF / E.ON) components auto-configure `metric_octopus_*`. If you have set `metric_spot_*`, `metric_energidataservice_*` or `metric_stromligning_*` yourself in `apps.yaml`,
your entry is kept and the rates for that direction (import or export) are not auto-configured, and a note is logged once. The other direction is still auto-configured.

A `metric_octopus_*` entry of your own is not treated as a different source, so auto-configuration still replaces it, unless you have also set one of the lower-ranked sources above for that direction. Then the `metric_octopus_*` line is left alone and, because it out-ranks them, is the one used, so remove it.

The [standing charge](#standing-charge) is not a rate source and is handled separately.

## Octopus Energy direct

If your electricity supplier is Octopus Energy then the simplest way to provide Predbat with your electricity pricing information is to connect Predbat directly to Octopus.
This is the recommended method, especially on Intelligent Octopus Go.
Predbat's own Octopus connection is maintained alongside Predbat, so fixes to how it reads Intelligent dispatches arrive with Predbat updates.
It can also tell whether Octopus has your car or your charger enrolled, which changes what the charge target means (see [Planned car charging](car-charging.md#planned-car-charging)).
Use the [Octopus Energy integration](#octopus-energy-home-assistant-integration) instead only if this method can't handle your setup.

- This method will not work correctly if you have multiple import or export meters.
- Intelligent Octopus Go cars and chargers are supported, including more than one on the same account: with **octopus_automatic** (on by default) Predbat sets up the car slots, smart charge control, ready time and charge target for you, and plans your battery charging around the Intelligent dispatches.
- Power Down Events (Saving sessions) are also supported, including Predbat auto-enrolling you to them (note you must be joined to both the Octopus Octopoints and then the Power Down schemes beforehand).

You should first log into your Octopus account and go to the [Accounts](https://octopus.energy/dashboard/new/accounts/) section and copy your Octopus account number e.g. `A-1234567`.

Then go to the [API Access page](https://octopus.energy/dashboard/new/accounts/personal-details/api-access), click 'regenerate API key' and copy your API key e.g. `sk_live_1as12355...`

Put the account number in `apps.yaml` and the API key in `secrets.yaml`, referenced with `!secret`:

```yaml
  octopus_api_account: 'XXXXXXXX'
  octopus_api_key: !secret octopus_api_key
```

The API key can read and change your Octopus account, so keep it out of `apps.yaml`, which is more likely to be shared or attached to a bug report - see [Storing secrets](apps-yaml.md#storing-secrets).

You don't need to set **metric_octopus_import**, **metric_octopus_export**, **metric_octopus_gas** or **metric_standing_charge** yourself.
With **octopus_automatic** on (the default), Predbat finds the tariffs whose agreements are active on your account and points those settings at its own `predbat_octopus_` sensors.
It sets the export and gas settings only when it finds an export or gas tariff.
It re-checks your account every 30 minutes, so a change of tariff is picked up without editing `apps.yaml`.
Any of these lines left in `apps.yaml` (for example the Octopus Energy integration's `re:` patterns from a template) are replaced for a tariff you have, unless you have set your own `metric_spot_*`, `metric_energidataservice_*` or `metric_stromligning_*` source for that direction. In that case your source is kept and the `metric_octopus_*` line is left as it is, so delete it, because it out-ranks your source. See [Which rate source is used](#which-rate-source-is-used).
A line for a tariff you don't have, such as **metric_octopus_export** with no export tariff, is not replaced: a `re:` pattern that matches no sensor is disabled with a warning in the log, and a sensor name that gives no rates records an error.
So delete them all, which also keeps `apps.yaml` showing what is really used.
Remove any **rates_import_octopus_url** or **rates_export_octopus_url** lines too: they take precedence over these settings, so Predbat would use the rates at those URLs instead.
If you turn **octopus_automatic** off, nothing is set for you and you must configure these settings by hand.

Predbat also reads your half-hourly billing from Octopus every few hours, for your import meter and your export meter if you have one, and shows it next to its own costs on the [History view](web-interface.md#plan-view) and in `sensor.predbat_billing` (see [Cost saving data](output-data.md#cost-saving-data)).

### Octopus Free energy sessions

Predbat can obtain details of Free energy sessions directly from the Octopus Web Site.
As Octopus do not publish an API for this information it has to be done by 'scraping' the website - there may be future issues with this if Octopus ever change the website format.
If you enable free energy sessions in Predbat then sessions will be considered even if you forget to sign-up to them in your Octopus account so be careful!

```yaml
  octopus_free_url: 'http://octopus.energy/free-electricity'
```

## Octopus Energy Home Assistant Integration

### Octopus Energy integration setup

Instead of the Octopus Energy direct method, Predbat can also work with the [Octopus Energy integration](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/).
[Octopus Energy direct](#octopus-energy-direct) is recommended unless it can't handle your setup, for example multiple import or export meters.

You can keep the Octopus Energy integration installed for your own dashboards and automations while Predbat uses its direct connection.
If you also set up the [direct connection](#octopus-energy-direct) (`octopus_api_account` and `octopus_api_key`), then with **octopus_automatic** on (the default) Predbat points its rate and Intelligent settings (`metric_octopus_import`, `octopus_intelligent_slot`, `octopus_ready_time`, `octopus_charge_limit` and so on)
at its own entities for the tariffs and Intelligent devices it finds on your account, replacing any lines in `apps.yaml` that point them at the integration's entities (except for a direction where you have set your own `metric_spot_*`, `metric_energidataservice_*` or `metric_stromligning_*` source - see [Which rate source is used](#which-rate-source-is-used))
(the ready time and charge limit are left alone if the Ohme integration has taken the car slots). You can remove those lines so `apps.yaml` shows what is really used.

The Octopus Energy integration connects to your Octopus Energy account and retrieves the tariffs you are on, and the current tariff rates.
If you change tariff within Octopus the integration will automatically retrieve the updated tariff information, and as tariff prices change, again they are automatically retrieved.

The integration also provides support for Intelligent Octopus charging to support (multiple) car charging.

Follow the instructions provided in the Octopus Energy integration documentation to install and set up the integration.

Once installed, you will need to configure the integration (go to Settings / Devices & Services / Integrations / Octopus Energy then click 'Configure')
and provide the integration with your 'Octopus API key' (that you obtain from your Octopus account: Personal Details / API access).

**CAUTION** To get detailed energy rates needed by Predbat you need to go into Home Assistant and manually enable the following Octopus Energy events which are disabled by default when the integration is installed:

```yaml
  event.octopus_energy_electricity_xxxxxxxx_previous_day_rates
  event.octopus_energy_electricity_xxxxxxxx_current_day_rates
  event.octopus_energy_electricity_xxxxxxxx_next_day_rates

  event.octopus_energy_electricity_xxxxxxxx_export_previous_day_rates
  event.octopus_energy_electricity_xxxxxxxx_export_current_day_rates
  event.octopus_energy_electricity_xxxxxxxx_export_next_day_rates

  event.octopus_energy_gas_xxxxxxxx_previous_day_rates
  event.octopus_energy_gas_xxxxxxxx_current_day_rates
  event.octopus_energy_gas_xxxxxxxx_next_day_rates
```

To enable the above events:

- Go to Settings / Devices & Services / Integrations, choose Octopus Energy, then *xx entities*
- You will see a list of entities (and events) supplied by the Octopus integration
- Click the 'Filter' symbol on the top right-hand corner (a series of lines in a downwards pointing arrow) and make sure all the options are selected
- Then in the left-hand-side search entities box, type "current_day"
- Click on the first event that comes up, check the name is the right one
- Click the cog wheel, then you should see the option to enable the event
- Click the option to enable the event and press 'Update' to make the change

Repeat this for the other events.

The gas rates are only required if you have a gas boiler, and an iBoost, and are [using Predbat to determine whether it's cheaper to heat your hot water with the iBoost or via gas](customisation.md#iboost-energy-rate-filtering)

Verify that the integration is working correctly in Home Assistant by going to 'Settings' / 'Developer Tools' / 'States', and entering 'octopus' in the 'Filter entities' box.
Confirm that the Octopus entities are being populated correctly.

### Configuring Predbat to use the Octopus Energy integration

The following configuration items in `apps.yaml` are used to configure Predbat to use the Octopus Energy integration.
They are set to a regular expression and should be auto-discovered so that Predbat automatically uses the Octopus Energy integration,
but you can comment out the regular expression lines to disable, or you set them manually.

- **metric_octopus_import** - Import rates from the Octopus Energy integration, should point to the sensor sensor.octopus_energy_electricity_METER_NUMBER_current_rate
- **metric_octopus_export** - Export rates from the Octopus Energy integration, should point to the sensor sensor.octopus_energy_electricity_METER_NUMBER_export_current_rate
- **metric_octopus_gas** - Gas rates from the Octopus Energy integration, should point to the sensor sensor.octopus_energy_gas_METER_NUMBER_current_rate
- **octopus_intelligent_slot** - If you have the Octopus Intelligent Go tariff this should point to the 'slot' sensor binary_sensor.octopus_energy_DEVICE_ID_intelligent_dispatching

metric_octopus_gas is (as above) only required to be configured if you are using Predbat to determine whether to heat your hot water via your iBoost or gas.

If you do not have an export rate or are not on the Octopus Go tariff, then the appropriate lines can be commented out in `apps.yaml`.

Note: Predbat using the Octopus integration rates relies upon the day rate events being enabled (see above) and the events and the sensor found by metric_octopus_xxx in `apps.yaml` being similarly named.<BR>
There have been occasions with some Octopus Integration installations where the event name is as above but the sensor name has a different prefix, e.g. sensor.electricity_METER_NUMBER_current_rate and not sensor.octopus_energy_electricity_METER_NUMBER_current_rate.<BR>
If this is the case then the sensor must be renamed to the correct format so that Predbat can function correctly.

**Note:** `metric_octopus_import` and `metric_octopus_export` are for sensors from the Octopus Energy integration (or the Predbat Octopus / Kraken component). They are what Predbat uses to detect an Agile tariff and to work out your AgilePredict region automatically.

For any other supplier use [metric_spot_import / metric_spot_export](#other-energy-spot-rate-sensor-integrations) - see [Which rate source is used](#which-rate-source-is-used).

### Standing charge

Predbat can also (optionally) include the daily standing charge in cost predictions.
The following configuration item in `apps.yaml` defaults to obtaining the standing charge from the Octopus Energy integration:

- **metric_standing_charge** - Standing charge in major currency unit (pounds, euros, etc). By default points to the Octopus Energy integration sensor sensor.octopus_energy_electricity_METER_NUMBER_current_standing_charge

The Predbat Octopus and Kraken components set `metric_standing_charge` from your supplier's figure whichever rate source you use, including `metric_spot_*`.

This overrides the default `re:(...)` pattern in the `apps.yaml` template. If you set `metric_standing_charge` to a fixed value yourself in `apps.yaml` (a standing charge in major currency unit, or a sensor name), your value is kept.

You can set it to a standing charge in major currency unit, e.g. 0.50 is 50p, or set it to zero
if you don't want the standing charge (and only have consumption usage) to be included in Predbat charts and output data.

### Power Down events (previously Octopus Saving Sessions)

Predbat can automatically join you to Octopus Power Down events - previously called Saving Sessions - and plan battery activity for the event period to maximise your income.

Note: **You must have signed up to both the Octopus Octoplus and then the Saving Session/Power Down schemes to benefit from these events**

Note 2: **You should not opt in for Axle short notice events alongside Octopus Saving Session/Power Down schemes as NESO rules only allow you to have a single DFS provider**

For Predbat to automatically manage Octopus Power Down events the following additional configuration item in `apps.yaml` is used.
Like the electricity rates, this is set in the `apps.yaml` template to a regular expression that should auto-discover the Octopus Energy integration.

- **octopus_saving_session** - Indicates if a Power Down/Saving Session event is active, should point to the sensor 'event.octopus_energy_ACCOUNT_ID_octoplus_power_down_events'.

```yaml
  octopus_saving_session: 're:(event.octopus_energy([0-9a-z_]+|)_(saving_session_events?|power_down_events))'
```

The Octopus Integration Power Down event:

```yaml
  event.octopus_energy_xxxxxxxx_octoplus_power_down_events
```

is disabled by default and will need [to be enabled as described above](#octopus-energy-integration-setup).

Octopus Energy integration v19.0.0 renamed this sensor from `..._octoplus_saving_session_events` to `..._octoplus_power_down_events`. The above pattern matches either name, so existing configurations keep working unchanged.
The old sensor is retained by the integration until **January 2027**, after which only the Power Down naming will exist. The new sensor ships disabled by default in Home Assistant
(`entity_registry_enabled_default: False`) - if Predbat's Octopus entity list does not show a Power Down sensor, [enable it in the entity registry first](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/faq/#there-are-entities-that-are-disabled-why-are-they-disabled-and-how-do-i-enable-them), otherwise Predbat will keep silently using the old sensor with no visible warning.

When a Power Down is available it will be automatically joined by Predbat and should then appear as a joined event within the next 30 minutes.

Auto-joining is controlled by the **switch.predbat_octopus_saving_auto_join** switch (On by default). Turn it Off if you want to decide which Power Down events to join yourself
(for example through the Octopus app). When auto-join is Off, Predbat still plans your battery activity for any events you have already joined - it just will not join
available events on your behalf.

If an available Power Down event overlaps an Axle VPP session (any overlap in time), Predbat will **not** auto-join the Power Down event, as the two events cannot both be honoured for the same period. The Axle session takes priority.

When auto-join is On, and there are no overlapping events, Predbat will join a Power Down event as soon as the event appears. In some cases this may not be desirable, to resolve this, **octopus_saving_auto_join_lead_hours** can be configured to set how soon Predbat is allowed to join the event (default 0 = join immediately). Setting a value of e.g. "3" would mean Predbat will wait until 3 hours before the start of the Power Down event before attempting to join.

Predbat will also **not** auto-join an event whose reward rate doesn't exceed the **octopus_saving_session_min_octopoints_per_kwh** configuration item in `apps.yaml` (default 0 octopoints/kWh - joins any event with a positive reward). Raise this if you want to also skip low-value events you don't consider worth the disruption.

In the Predbat plan, for joined Power Down events the energy rates for import and export will be overridden by adding the assumed saving rate to your normal rate.
The assumed rate will be taken from the Octopus Energy integration and converted into pence
using the **octopus_saving_session_octopoints_per_penny** configuration item in `apps.yaml` (default is 8).
If **switch.predbat_octopus_event_baseline** is On then Predbat will adjust the Power Down reward using its calculated [baseline energy figure](#predbats-power-down-baseline) for the Power Down event period.

Octopus uses the name "Power Up" for two different kinds of event, which Predbat prices differently:

- A **paid Power Up** (Octopus event type `TURN_UP`) is an event that rewards you in Octopoints for importing *more* than usual. You still pay your normal rate for the import.
- A **free Power Up** is a free electricity event: import during it costs nothing. These are covered in [Octopus free (Power Up) events](#octopus-free-power-up-events) below,
  along with **input_number.predbat_load_scaling_free**.

For a joined paid Power Up, Predbat takes the assumed saving rate off your normal import and export rates instead of adding it.
Import during the event then looks cheaper (below zero if the reward is bigger than your normal rate, which shows in the plan as a negative import rate),
and export looks less valuable, as exporting gives up reward. Predbat can only tell a paid Power Up from a Power Down when the event's event type reaches it:

- With Octopus Direct (`octopus_api_key` set in Predbat) Predbat reads the type with the event and prices a joined paid Power Up this way.
- The Octopus Energy integration lists joined paid Power Ups on its Power Up events sensor, together with free Power Ups and Weekend Happy Hours, without their type or reward.
  Predbat reads that sensor as **octopus_free_session**, so it plans a joined paid Power Up as a free Power Up (zero import rate) rather than at your normal rate less the reward.

If you normally cut back your house usage during a Power Down event then you can change **input_number.predbat_load_scaling_saving** to allow Predbat to assume an energy
reduction in this period. E.g. setting to a value of 0.8 would indicate you will use 80% of the normal consumption in that period (a 20% reduction).
This is not applied to a paid Power Up, where you are asked to use more, not less.

As the Power Down import and export rates are very high compared to normal Predbat will plan additional export during the Power Down period.
If necessary, a pre-charge may happen at some point during the day to maintain the battery right level for the event.
This needs the automatic import threshold (**input_number.predbat_rate_low_threshold** set to 0): a manual threshold is a cap
Predbat will not charge above, even ahead of an event - see [rate thresholds](customisation.md#battery-margins-and-metrics-options).

Note that Predbat's operational mode **select.predbat_mode** must be set to either 'Control charge'
or 'Control charge & discharge' for Predbat to be able to manage the battery for the Power Down event.

If you do not have an export tariff then forced export will not apply and Predbat will just ensure you have enough battery charge to see you through the Power Down period.

If you do not want Predbat to automatically join Octopus Power Down events and manage your battery activity for the event,
simply delete or comment out the **octopus_saving_session** entry in `apps.yaml`.

#### Calculating the Power Down reward

Octopus rewards Power Down events on the *change* in your net energy use (import minus export) compared with your baseline use for the same half-hours:
the average over the last 10 weekdays for a weekday event, or the last 4 weekend days for a weekend or bank holiday event
(see the [Octopus Saving Sessions FAQ](https://octopus.energy/blog/saving-sessions-faqs/#down)). Days that had a Power Down event on them are skipped from the comparison so the baseline may extend backwards over more than 10 calendar weekdays/4 weekend days.

By default Predbat will value every kWh exported (or import avoided) during the event at the full reward rate. If your battery normally covers your evening peak, or Predbat normally exports at that time, your baseline is already low and the reward you actually receive can be much smaller than the plan assumes.

Predbat estimates that baseline energy for the Power Down event (see [Predbat's Power Down baseline](#predbats-power-down-baseline) below), and if you turn on **switch.predbat_octopus_event_baseline** it will use the baseline energy figure to value what your real reward will be: event rate multiplied by the amount the plan's predicted net import (import minus export) exceeds the baseline, in each half hour of the event.

If you don't want to turn on the baseline switch (or sufficient history has not yet built up for Predbat to determine the event baseline), and find that your Power Down events are over-valued, you can reduce or remove the event's influence on the plan while still letting Predbat auto-join, so you keep whatever reward you do earn:

- Increase **octopus_saving_session_octopoints_per_penny** in `apps.yaml`. The session rate is the octopoints per kWh divided by this value, so e.g. `100000` makes it
  effectively zero and Predbat plans the session like any other day (any **input_number.predbat_load_scaling_saving** you have set below 1.0 still applies to the session).
- Or raise **octopus_saving_session_min_octopoints_per_kwh** so low-value sessions are not joined at all.

#### Predbat's Power Down baseline

To work out the real reward, Predbat keeps its own record of your half-hourly net import (import minus export), worked out from your **import_today** and **export_today**
history, for the last 60 days (about 30 KB). It works the same whether you use the Octopus Energy integration or Predbat's direct Octopus connection.
From this it calculates each upcoming event's baseline following NESO's published rules for the Demand Flexibility Service (the P376 method), which Octopus's Power Down events are part of:

- **Weekday events:** the average of the same half hour on the 10 most recent eligible weekdays (or all of them if only 5-9 are available).
- **Weekend and bank holiday events:** the 4 most recent eligible weekend or bank holiday days, averaging the middle two.
- **Eligible days** exclude every day with an Octopus Power Down event, whether you joined it or not, and days with an Axle event that Predbat first saw on the day it ran
  (Axle's short-notice events are Demand Flexibility Service events; its day-ahead events are not). Weekend Happy Hours do not count as event days.
- Half hours are matched by UK clock time, so baselines stay correct across the clocks changing.

The baseline of each upcoming event is published in **predbat.octopus_event_baseline**: the state is the next event's total baseline energy (kWh of net import - negative means
you normally export at that time), and the `events` attribute lists every upcoming joined or available event with its per-half-hour baseline
(`baseline_kwh`, net import per half hour, so negative means export). An event shows no baseline
until there is enough history: at least 5 eligible weekdays for a weekday event, or 4 eligible weekend or bank holiday days for a weekend one.

Building that history takes time. On a new install Predbat starts from whatever import and export entity state history Home Assistant already holds, usually only 7 to 10 days,
and then adds each day as it goes. Every event day is left out, so if Octoplus runs events on most weekdays, as can happen in extended cold spells, it can take
several weeks to collect 5 eligible weekdays. Until then events are planned assuming no baseline, with the event rate on every net kWh, and the sensor shows the baseline as `unknown`.

The baseline is built from your own import and export sensors (as configured for Predbat), not Octopus's meter readings, so it is only as accurate as those sensors.

Treat the baseline, and the reward worked out from it, as an estimate: in testing we have found that it rarely exactly matches Octopus's award.

The main reason for the difference in the Predbat baseline and the baseline Octopus uses is which days count as event days. Predbat leaves out the days you had a Power Down event, but Octopus appears to leave out every
working day on which it bid into a Demand Flexibility Service event in your DFS zone, regardless of whether or not NESO accepted that Octopus bid, and whether or not you were offered an event that day.

NESO publishes every supplier's DFS bids, by zone, on [the NESO DFS data portal](https://www.neso.energy/data-portal/demand-flexibility), and in testing, also leaving out every day where Octopus bid for an event in your zone brought Predbat's baseline estimate much closer to Octopus's awards. Even then it was not exact.

Predbat does not use the NESO data, because the gain is small next to the extra complexity (another data source, and needing to know each user's DFS zone, which is not the same as their Octopus or DNO region).

Once a Power Down event has been identified, regardless of whether you have joined it or not, each Power Down event in `events`  shows how the plan would do against its baseline:

- the plan's net import per half hour (`predicted_net_kwh`),
- whether each half hour beats the baseline (`beats_baseline`, true or false),
- the `expected_reward_pence` and `expected_octopoints`,
- what a plan credit for the event would be when ignoring the baseline (`plan_assumed_pence`: the event rate on every kWh exported, with no baseline),
- the difference to that plan credit taking account of the baseline energy (`correction_pence`).

Once a Power Down event is joined, `next_expected_reward_pence` is the expected reward for the next joined event. To read the next event's expected reward from a dashboard without searching `events`, `next_event_expected_reward_pence` is the expected reward for the next event whether or not you have joined it, and `next_event_joined` is true or false to say which. Until you join, the plan has no reason to beat the baseline for the event, so its expected reward is the one for a plan made without the event's rate and is usually low or zero; it rises once you join and the plan responds. As Octopus only pays for the energy beyond the baseline in each half hour, the expected reward is usually well below `plan_assumed_pence`.

Events from the Octopus Energy integration, which only lists Power Down events there, show `event_type` as `TURN_DOWN`.

These figures do not change the plan unless you turn on **switch.predbat_octopus_event_baseline** (default Off).  With it On, whenever every joined event in the plan has a baseline, Predbat makes a second plan without the event's rate uplift, and compares the two with each valued at the reward Octopus would really pay for what that plan does during the event. It uses whichever works out cheaper from its next cycle on.

A plan made without the Power Down event can be cheaper - for example when the baseline is a large export that the battery can't beat, and running down the battery would mean that you'd then have to grid import later in the evening.

- A switch between the two plans needs to save at least **input_number.predbat_metric_min_improvement_plan** (default 2p), the same margin any new plan must beat the old one by, so the plan doesn't flip back and forth.
- It also only switches when the two plans predict a different net import in the event's half hours (by more than 0.05 kWh in at least one). If both plans do the same thing during the event, any difference in cost comes from the rest of the plan, which Predbat's optimiser can settle slightly differently each time it plans, so there is nothing to gain by switching.
- The second plan is made at most every 30 minutes, or when the joined events change, so the extra planning time is small. Every 30 minutes keeps the comparison close to the plan in force; comparing less often would mean weighing the event against an older plan, which is less meaningful.
- With debug mode (`switch.predbat_debug_enable`) on, Predbat uses its much slower Python planner and writes far more to the log, so each plan, and the second plan for the comparison, takes many times longer: several minutes each on a Raspberry Pi. The comparison still runs in debug mode, so its working shows in the log, but only turn debug mode on when you need that level of detail.
- If any joined event in the plan has no baseline yet, the plan prices the event in assuming no baseline - i.e. reward given for every kWh exported.
- `plan_with_event` on **predbat.octopus_event_baseline** shows which plan is in use (empty when no comparison applies, such as with no joined event in the plan), and `plan_comparison` shows the last comparison: the true cost and expected
  reward of each plan, in pence, whether they predict the same net import in the event (`same_event_net`), and when it was made.

With the switch On and a baseline available for an event, Predbat will value each joined event with its real reward.
The published Predbat plan, its Cost and Total Cost columns, the predicted cost sensors, **predbat.rates** and **predbat.rates_export**, and **predbat.cost_today** will all use an adjusted rate that takes account of the baseline in each half hour of the event: the reward Octopus would pay divided by the half hour's net import or export, or nothing extra when the half hour doesn't beat the baseline.
Half hours still to come use the plan's prediction; half hours already over use the net import Predbat recorded, so cost today shows the reward actually earned.

For example, an event whose headline 'Octopoints to money' rate is 16p/kWh might show as only a few pence extra on the import and export rates, because the baseline means most of the exported energy would not earn the Octopoints reward, only the energy exported in excess of the baseline.

If you have no export tariff, or your battery exports very little during the event, the reward is spread over the predicted energy left in that half hour.
A half hour that beats the baseline but still imports a little, or exports only a little, can then show an unusual rate: a negative import rate, or a very high export rate.

For example, with no export tariff, a 25p tariff and a 100p/kWh event, a half hour that imports 1.2 kWh against a 2 kWh baseline earns 80p, which shows as an import rate of about -42p/kWh: 1.2 kWh × -42p = -50p, which is the 30p the import costs less the 80p reward.
The plan's costs and **predbat.cost_today** are all correct; only the rate looks odd. Your export rate is never changed when you have no export tariff.

Predbat's plan optimiser still optimises with the full Power Down event rate added to the import and export rates, because once the baseline is beaten every extra kWh does earn the full rate.

Predbat's tariff comparison is not adjusted: by design it includes a joined Power Up/Down event only in the current tariff's figures, at the full event rate, and not in the tariffs it compares against.

With the switch On, Predbat handles a Power Down event in two stages:

1. **Joining.** With **switch.predbat_octopus_saving_auto_join** On, Predbat joins an event if its headline rate is at least `octopus_saving_session_min_octopoints_per_kwh`,
   exactly as without this switch. Power Down events are usually announced on the day, often early afternoon for a late-afternoon event, before Predbat
   can know much about how the event will go, and Octopus doesn't penalise you for missing the baseline. So joining generally costs nothing.
2. **Planning.** Once an event is joined and has a baseline, Predbat decides every 30 minutes, using its latest load and solar forecasts, whether
   chasing the event is worth changing the plan for, as above.

So an event can be auto-joined and then planned without the event being priced in, typically when the baseline is a large export that the battery can't beat.
That is expected: Predbat has judged that changing the plan won't earn more than it costs.
Normal running can still beat the baseline in some half hours, so the event may still earn a little. `plan_comparison` on **predbat.octopus_event_baseline** shows the expected reward of each plan.

### Intelligent dispatches cancelled for an export

With **switch.predbat_car_charging_cancel_for_export** On the plan can cancel a car charging slot to export over it, for example to export through a Power Down event that overlaps an Intelligent Octopus dispatch - see [Cancelling a car slot for an export](car-charging.md#cancelling-a-car-slot-for-an-export).
Octopus bills a half hour of a dispatch at the cheap rate only when the car charges in it, so the plan prices a cancelled dispatch the way it would be billed:

- Outside the fixed 23:30-05:30 off-peak window, the half hours of a cancelled dispatch are costed at the peak rate (the highest base import rate in the forecast) instead of the dispatch rate. Inside 23:30-05:30 they are cheap anyway and keep their rate.
- A half hour that another car's dispatch, one that is not cancelled, still covers stays cheap, as the rate applies to the whole house. A Power Down event or Power Up event rate on it still applies.
- Under the window billing rule (**intelligent_dispatch_billing** set to `window`, the default with `kraken_provider: eon`) the supplier bills the whole planned dispatch at the cheap rate whether or not the car charges, so a cancelled dispatch keeps its cheap rate.
- Octopus smart control is never touched: Predbat does not suspend smart charging or change your target. The car is held off at its charger, and Octopus goes on planning and reporting its dispatches as normal.

### Octopus free (Power Up) events

Predbat can automatically detect Octopus free events - now called Power Up events - and adjust your battery plan accordingly. These are free Power Ups, priced at a zero import rate; a paid Power Up (`TURN_UP`), which rewards extra import in Octopoints, is priced differently - see [Octopus Saving sessions](#power-down-events-previously-octopus-saving-sessions). Note that this is derived from external sources, which do not verify your eligibility for free sessions.

For Predbat to automatically manage Octopus free sessions the following additional configuration item in `apps.yaml` is used.

Note: **You must have signed up to the Octopus Octoplus scheme and eligible to benefit from these events**

Like the electricity rates, this is set in the `apps.yaml` template to a regular expression that should auto-discover the Octopus Energy integration.

**octopus_free_session** - Will point to the free event sensor that is exposed by the Octopus Energy Integration. This event sensor contains the dates/times of
all the free events.

```yaml
  octopus_free_session: 're:(event.octopus_energy_([0-9a-z_]+|)_octoplus_(free_electricity_session_events|power_up_events))'
```

The Octopus Integration Power Up event:

```yaml
  event.octopus_energy_xxxxxxxx_octoplus_power_up_events
```

is disabled by default and will need [to be enabled as described above](#octopus-energy-integration-setup).

Octopus Energy integration v19.0.0 renamed this sensor from `..._octoplus_free_electricity_session_events` to `..._octoplus_power_up_events`. The above pattern matches either name, so existing
configurations keep working unchanged. The old sensor is retained by the integration until **January 2027**, after which only the Power Up naming will exist.

Note: **This event may need to be enabled in Home Assistant first** - the new Power Up sensor ships disabled by default (`entity_registry_enabled_default: False`), so if it is not appearing in
Predbat's entity list, enable it in the entity registry - see [How to Enable Octopus events](https://bottlecapdave.github.io/HomeAssistant-OctopusEnergy/faq/#there-are-entities-that-are-disabled-why-are-they-disabled-and-how-do-i-enable-them)

If you normally increase your house usage during a free session then you can change **input_number.predbat_load_scaling_free** to allow Predbat to assume an energy
increase in this period. E.g. setting to a value of 1.2 would indicate you will use 20% more energy than normal during this period. (Default is 1.2)

If you do not want Predbat to see these sessions then comment out the **octopus_free_session** setting.

Note: If the above is not working due to a lack of data (via a 3rd party service) Predbat can scrape directly from the Octopus Web Site, this may
not work in future if Octopus ever change the website format. If you enable this then sessions will be considered by Predbat even if you forget to sign-up to free electricity sessions in your Octopus account so be careful!

```yaml
  octopus_free_url: 'http://octopus.energy/free-electricity'
```

## Octopus Rates URL

As an alternative to the Octopus Direct or Octopus Energy integration methods, for Octopus Energy customers,  you can configure Predbat to get the electricity rates directly online from the Octopus website.

In `apps.yaml` configure the following lines:

- **rates_import_octopus_url** to point to the appropriate import tariff URL on the Octopus website
- **rates_export_octopus_url** to point to the export tariff URL

e.g. for Flux (DNO region A):

```yaml
  rates_import_octopus_url: "https://api.oegb-kraken.energy/v1/products/FLUX-IMPORT-23-02-14/electricity-tariffs/E-1R-FLUX-IMPORT-23-02-14-A/standard-unit-rates"
  rates_export_octopus_url: "https://api.oegb-kraken.energy/v1/products/FLUX-EXPORT-23-02-14/electricity-tariffs/E-1R-FLUX-EXPORT-23-02-14-A/standard-unit-rates"
```

or for Agile (DNO region A):

```yaml
  rates_import_octopus_url: "https://api.oegb-kraken.energy/v1/products/AGILE-24-10-01/electricity-tariffs/E-1R-AGILE-24-10-01-A/standard-unit-rates"
  rates_export_octopus_url: "https://api.oegb-kraken.energy/v1/products/AGILE-OUTGOING-19-05-13/electricity-tariffs/E-1R-AGILE-OUTGOING-19-05-13-A/standard-unit-rates/"
```

If you configure `rates_import_octopus_url` (or `rates_export_octopus_url`) Predbat uses it in preference to every other rate source - see [Which rate source is used](#which-rate-source-is-used).

Octopus has moved its API from `api.octopus.energy` to `api.oegb-kraken.energy`, and the old address will stop working in due course.
If your URLs still use `api.octopus.energy`, Predbat fetches them from the new address for you and logs a reminder; change them to `api.oegb-kraken.energy` when convenient.

A full list of available Octopus products is at <https://api.oegb-kraken.energy/v1/products/>.

If you view this page, search for the tariff by name, then copy the URL it shows into a new tab.

E.g. <https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/>

Look through that page to find the right URL for usage charges in your DNO area

<https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/electricity-tariffs/E-1R-GO-VAR-22-10-14-A/standard-unit-rates>

(For area A)

Configuring the Octopus rates URL is an expert feature as Octopus change the available products from time to time, so for most users, the Octopus Direct or Octopus Energy integration are simpler solutions.

## Kraken integration for EDF or Eon.Next

If you are a customer or EDF or Eon.Next, you can use the [Kraken component](components-energy.md#kraken-energy-kraken) to auto-discover your energy rates.

The following entries are required for the Kraken component in `apps.yaml`:

```yaml
  kraken_provider: edf or eon
  kraken_account_id: A-12345678
  kraken_export_account_id: A-87654321
  kraken_auth_method: api_key or email
  kraken_key: !secret kraken_key
  kraken_email: myemail@example.com
  kraken_password: !secret kraken_password
```

Full details of what to configure are given in the [component documentation](components-energy.md#kraken-energy-kraken)

As with Octopus, Predbat reads your half-hourly billing every few hours and shows it on the [History view](web-interface.md#plan-view) and in `sensor.predbat_billing`.
E.ON Next publishes each half hour as a single charge rather than split into rate buckets.

If you have an EV on a smart-charging tariff with Eon.Next (such as Next Drive Smart), Eon bills every half hour of a planned charging dispatch at the cheap rate whether or not the car charged in it, unlike Octopus Intelligent.
With `kraken_provider: eon` Predbat prices dispatches that way automatically; see **intelligent_dispatch_billing** in the [car charging documentation](car-charging.md) to change it.

With `kraken_provider: edf`, free hours you have booked through EDF Flextras are read from EDF every 30 minutes and priced at 0p in the plan, in the same way as [Octopus free electricity sessions](#octopus-free-power-up-events).
They are published on `sensor.predbat_kraken_<account>_free_electricity`.

Predbat also reads confirmed one-off bookings from EDF's separate free energy events screen, and publishes them on the same sensor. EDF may stop listing the available slots after a booking locks; Predbat keeps a known confirmed window while the event data is missing or unreadable. If EDF explicitly shows that a future booking is no longer confirmed, Predbat removes its 0p rate. Hours that have already started are kept for recent cost calculation.

EDF Power Perks sessions are announced by text message only and are not available from EDF's API, so they are not picked up automatically - use the [manual rate overrides](#manually-over-riding-energy-rates) to add one.

## Energidataservice Integration

<https://github.com/MTrab/energidataservice>

If your electricity supplier provides data through the Energi Data Service, you can use the Energidataservice integration to fetch real-time and future electricity pricing data.
This integration allows you to automatically retrieve rates and apply them within your energy management system, including optional tariff adjustments for greater accuracy.

The integration processes hourly pricing data and converts it into (by default) 30-minute intervals, making it ideal for scheduling and optimising energy usage.

### Configuring Predbat to Use the Energidataservice Integration

The following configuration items in `apps.yaml` are used to configure Predbat to use the Energidataservice integration. These items must be set explicitly to ensure that Predbat retrieves the correct import and export rates.

- **metric_energidataservice_import** - Import rates from the Energidataservice integration. This should point to the sensor that provides hourly import rates, such as sensor.energi_data_service.

- **metric_energidataservice_export** - Export rates from the Energidataservice integration. This should point to the sensor that provides hourly export rates (e.g., solar feed-in rates), such as sensor.energi_data_service_export.

## Stromligning Integration

Strømligning is a Danish electricity price comparison service that provides detailed 15-minute interval pricing data.
Unlike Energi Data Service, where Predbat reads both today's and tomorrow's prices from a single sensor entity per rate type using the `raw_today` and `raw_tomorrow` attributes, Strømligning requires 4 separate sensors:
two for import prices (today and tomorrow) and optionally two for export prices (today and tomorrow).

Each Strømligning sensor should provide attributes with the following format:

- **prices_today** or **prices_tomorrow** - List of price intervals with:
    - `price` - Price value
    - `start` - Start time in ISO format (e.g., '2025-11-08T00:00:00+01:00')
    - `end` - End time in ISO format (e.g., '2025-11-08T00:15:00+01:00')

### Configuring Predbat to Use the Strømligning Integration

The following configuration items in `apps.yaml` are used to configure Predbat to use Strømligning sensors:

**Import Rates (Required):**

- **metric_stromligning_import_today** - Sensor for today's import prices (must have `prices_today` attribute)
- **metric_stromligning_import_tomorrow** - Sensor for tomorrow's import prices (must have `prices_tomorrow` attribute)

**Export Rates (Optional):**

- **metric_stromligning_export_today** - Sensor for today's export prices (must have `prices_today` attribute)
- **metric_stromligning_export_tomorrow** - Sensor for tomorrow's export prices (must have `prices_tomorrow` attribute)

Example configuration in `apps.yaml`:

```yaml
  metric_stromligning_import_today: 'sensor.stromligning_import_today'
  metric_stromligning_import_tomorrow: 'sensor.stromligning_import_tomorrow'
  metric_stromligning_export_today: 'sensor.stromligning_export_today'
  metric_stromligning_export_tomorrow: 'sensor.stromligning_export_tomorrow'
```

## Other Energy Spot Rate sensor integrations

Predbat can use the spot (and forecast) prices of any energy supplier or country. Different spot rate integrations format their attribute data differently, so a template sensor
is normally needed to convert them into a sensor with `raw_today` and (optionally) `raw_tomorrow` attributes, which are then configured in `apps.yaml`:

```yaml
  metric_spot_import: 'sensor.current_buy_electricity_price_raw'
  metric_spot_export: 'sensor.current_sell_electricity_price_raw'
  metric_standing_charge: 0.50
```

- **metric_spot_import** - Import rates, a sensor with `raw_today` / `raw_tomorrow` attributes as described below
- **metric_spot_export** - Export rates, same format (optional)

These are read independently of the Octopus handling. A `metric_spot_*` sensor is never treated as an Octopus tariff: Agile detection (`futurerate_adjust_auto`) and the automatic AgilePredict region lookup only look at `metric_octopus_*`, so a spot sensor cannot trigger either.

If you are moving a sensor from `metric_octopus_import` / `metric_octopus_export` to `metric_spot_import` / `metric_spot_export`, remove (or comment out) the `metric_octopus_*` lines when you add the new ones.
While both are set `metric_octopus_*` is used, `metric_spot_*` is ignored, and a warning is logged.

The AgilePredict forecast is designed for Octopus Agile tariffs and should be left off for other suppliers. (It can only be used alongside spot rates if you explicitly turn on `futurerate_agilepredict` and `futurerate_adjust_import` / `futurerate_adjust_export` and set `futurerate_agilepredict_region` yourself).

The separate Nord Pool day-ahead future rate options (`futurerate_url` with `futurerate_adjust_import` / `futurerate_adjust_export`) are independent of the rate settings, and work with whichever import and export rates Predbat has loaded.

!!!
    `metric_octopus_import` and `metric_octopus_export` also accept sensors in this format, but that is deprecated - see [Which rate source is used](#which-rate-source-is-used).
    Predbat logs a one-off warning and you should move to using `metric_spot_import` / `metric_spot_export`.

### Sensor data format

`raw_today` is a list with one entry per slot. `raw_tomorrow` is optional and holds the next day's slots, which many suppliers only publish part way through the day.
The slots must cover the whole period with no overlaps, and must match your [plan interval](#plan-interval): for 15 minute rates add `plan_interval_minutes: 15` to `apps.yaml`.
Times are ISO 8601 format with a timezone offset, e.g. `2025-01-01T00:00:00+01:00`.

There are different allowable key formats for each slot and Predbat picks the format from the keys of the **first** entry in the `raw_today` / `raw_tomorrow` list:

| Slot keys | Rate unit | What Predbat does |
| --------- | --------- | ----------------- |
| `start`, `end`, `value` | currency per kWh (e.g. €/kWh) | multiplies by 100 |
| `from`, `till`, `price` | currency per kWh | multiplies by 100 |
| `start`, `end`, `price` | currency per kWh | multiplies by 100 |
| `from`, `to`, `rate` | pence / cents per kWh | uses the value as is |
| `valid_from`, `valid_to`, `value_inc_vat` | pence / cents per kWh | uses the value as is |

The first format is recommended for new sensors. **The most common mistake is feeding cents into a `value` or `price` sensor, which then makes every price 100 times too high.**
Use one format consistently within a sensor, and the same unit for the whole list.

An example of the structure of the attribute, with prices in €/kWh:

```yaml
raw_today:
  - start: "2025-01-01T00:00:00+01:00"
    end: "2025-01-01T00:15:00+01:00"
    value: 0.1234
  - start: "2025-01-01T00:15:00+01:00"
    end: "2025-01-01T00:30:00+01:00"
    value: 0.1198
  # ...one entry per slot until the end of the day
raw_tomorrow:
  - start: "2025-01-02T00:00:00+01:00"
    end: "2025-01-02T00:15:00+01:00"
    value: 0.1105
  # ...
```

The sensor itself must be available and have a `raw_today` attribute. A sensor with no `raw_today` data is reported in the Predbat log and its rates are not used.

Template sensors that carry up to ~200 slots can [exceed Home Assistant's recorder attribute size limit (16 KB), in which case HA warns that the attributes are not stored](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log). Predbat reads the live state, so you can exclude these sensors from the recorder.

#### Forecast range (optional)

A slot can also carry `low` and `high` keys next to its price, in the same unit as the price (so they are multiplied by 100 too when the price is).
They are the provider's own low and high forecast for that slot, for example the range a supplier publishes around a price that is not yet final.
Predbat shows this range on the [Rates chart](web-interface.md) and in the `results_range` attribute of `predbat.rates` / `predbat.rates_export`; it is not used for planning.
Providers do not say how likely a price is to fall within their range, and Predbat cannot check, so treat it as the provider's own forecast rather than a percentile.
Where Predbat replaces a slot's price (an Intelligent Octopus dispatch, a saving session or a rate override), that slot shows no range.

```yaml
raw_today:
  - start: "2025-01-01T17:00:00+01:00"
    end: "2025-01-01T17:30:00+01:00"
    value: 0.31
    low: 0.26
    high: 0.47
```

### Czech Republic example

Czech republic has moved to 15 minute spot pricing.

To make sure Predbat calculates 15-minute pricing correctly, add `plan_interval_minutes: 15` to `apps.yaml`.

```yaml
  metric_spot_import: 'sensor.current_buy_electricity_price_raw'
  metric_spot_export: 'sensor.current_sell_electricity_price_raw'
  plan_interval_minutes: 15
```

The template below produces the `start` / `end` / `value` format (prices in CZK/kWh, which Predbat multiplies by 100).

<https://github.com/rnovacek/homeassistant_cz_energy_spot_prices>

```yaml
{% set attributes = states.sensor.current_buy_electricity_price.attributes %}
            {% set attributes = states.sensor.current_buy_electricity_price_15min.attributes %}
            {% set datetime_dict = zip(attributes.keys() | map('as_datetime', default={}), attributes.values()) | selectattr(0, 'datetime') %}
            {% set ns = namespace(output=[]) %}
            {% for start_time, price in datetime_dict %}
              {% if start_time < today_at() + timedelta(days=1) %}
                {% set ns.output = ns.output + [{'start': start_time.isoformat(), 'end': (start_time + timedelta(minutes=15)).isoformat(), 'value': price | round(5)}] %}
              {% endif %}
            {% endfor %}
            {{ ns.output | sort(attribute='start') }}
```

Full code for CZ energy spot rate template:
<https://gist.github.com/ziat007/9c33453d5fa24b037d764dc40786f977>

(flat clamped sell price sensor is used to trick Predbat when invertor is set to block export during negative pricing)

### Frank Energie Export rates with export fee

The [Frank Energie integration](https://github.com/HiDiHo01/home-assistant-frank_energie) provides import and export rates for Frank Energie customers in the Netherlands.
However the integration provides only the market rates and does not include the export fixed fee of 0.0115 per kWh.

A template sensor can be used to manipulate the rates provided by the integration and add the required fee:

```yaml
      # Export to Grid Payment
      - name: "Frank export price schedule (€/kWh)"
        unique_id: frank_export_price_schedule_eur_kwh
        unit_of_measurement: "€/kWh"
        icon: mdi:currency-eur
        state_class: measurement
        state: >
          {% set src = 'sensor.frank_energie_prices_current_electricity_market_price' %}
          {% set fee = states('input_number.frank_export_fee_eur_per_kwh') | float(0.0115) %}
          {% set arr = state_attr(src, 'prices') or [] %}
          {% set now_ = now() %}
          {% set price = states(src) | float(0) %}
          {% for b in arr %}
            {% if now_ >= as_datetime(b['from']) and now_ < as_datetime(b['till']) %}
              {% set price = b['price'] | float(0) %}
            {% endif %}
          {% endfor %}
          {{ (price - fee) | round(5) }}
        attributes:
          raw_today: >
            {% set src = 'sensor.frank_energie_prices_current_electricity_market_price' %}
            {% set fee = states('input_number.frank_export_fee_eur_per_kwh') | float(0.0115) %}
            {% set arr = state_attr(src, 'prices') or [] %}
            {% set out = namespace(list=[]) %}
            {% for b in arr %}
              {% set p = (b['price'] | float(0)) - fee %}
              {% set item = {'from': b['from'].strftime('%Y-%m-%dT%H:%M:%S%z'), 'till': b['till'].strftime('%Y-%m-%dT%H:%M:%S%z'), 'price': (p | round(5))} %}
              {% set out.list = out.list + [item] %}
            {% endfor %}
            {{ out.list | tojson }}
```

Then configure Predbat to use the sensor for export rates (the sensor's `from` / `till` / `price` slots are in €/kWh and are multiplied by 100):

```yaml
  metric_spot_export: 'sensor.frank_export_price_schedule_eur_kwh'
```

## Rate Bands to manually configure Energy Rates

If you are not an Octopus Energy customer, or you are but your energy rates repeat simply, you can configure your rate bands in `apps.yaml` using rates_import/rates_export/rates_gas.

Add the following entries to `apps.yaml` to define the pattern of rates over 24 hours:

```yaml
  rates_import:
    - start: "HH:MM:SS"
      end: "HH:MM:SS"
      rate: pence
  rates_export:
    - start: "HH:MM:SS"
      end: "HH:MM:SS"
      rate: pence
  rates_gas:
    - start: "HH:MM:SS"
      end: "HH:MM:SS"
      rate: pence
```

**start** and **end** are in the time format of "HH:MM:SS" e.g. "12:30:00" and should be aligned to 30 minute slots normally, i.e. end with ":30:00" or ":00:00".
If you have set a different [plan interval duration](#plan-interval) for your energy provider, e.g. 15 minute intervals, then make sure the start and end times align with the interval periods.

The start and end times for the different rates **must** cover the whole 24 hour period with no gaps!
**rate** is in pence e.g. 4.2

**day_of_week** Can also be used to control rates on specific days. You can specify one day or multiple days split by a comma.
Note: Day 1 = Monday, 2 = Tuesday .... 7 = Sunday

e.g:

```yaml
  rates_import:
    - rate: 15
      day_of_week: "1,2,3,4,5"
    - rate: 10
      day_of_week: "6,7"
```

start and end can be omitted and Predbat will assume that you are on a single flat-rate tariff.

If there are any gaps in the 24-hour period then a zero rate will be assumed.

**utc** can be set to `true` on a rate band to say that its start and end times are given in UTC
rather than local time. Predbat then shifts the band by the local offset, so it stays aligned with
your meter through British Summer Time instead of running an hour early. Use this when your meter's
schedule is fixed to UTC - Octopus fixes the Economy 7 smart-meter off-peak period to 00:30-07:30 UTC,
which falls at 01:30-08:30 local during BST.

```yaml
  rates_import:
    - start: "00:30:00"
      end: "07:30:00"
      rate: 13.04
      utc: true
    - start: "07:30:00"
      end: "00:30:00"
      rate: 29.26
      utc: true
```

The gas rates are only required if you have a gas boiler, or an iBoost, and are using Predbat to determine whether it's cheaper to heat your hot water with the iBoost or via gas.

## Manually configuring Octopus off-peak times

Predbat works out the off-peak period of a day/night (two-register) Octopus tariff from the meter's
own time-of-use labels, and falls back to the standard window for the tariff type if those are not
available. If neither matches the bands your meter actually switches on, set `octopus_night_times`
in apps.yaml to state them by hand. The **times** come from this setting while the **rates**
continue to come from the Octopus integration, so you do not have to maintain the prices yourself:

```yaml
  octopus_night_times:
    - start: "01:00:00"
      end: "05:00:00"
    - start: "13:00:00"
      end: "16:00:00"
    - start: "20:00:00"
      end: "22:00:00"
```

Entries use the same start/end format as the rate bands above, and any number of off-peak blocks a
day can be given - useful for an Economy 10 style meter with several off-peak periods. Every period
not covered by an entry is charged at the day rate.

As with the rate bands, `utc: true` marks an entry as being given in UTC rather than local time:

```yaml
  octopus_night_times:
    - start: "00:30:00"
      end: "07:30:00"
      utc: true
```

This setting takes precedence over both the meter's reported schedule and the built-in defaults, so
only set it if you have confirmed the real switching times - your bills, rather than the cost
estimates in the Octopus account area, are the thing to check against.

## Manually over-riding energy rates

You can also override the import or export energy rates (regardless of whether they are set manually or via the Octopus Energy integration) by using the override feature in `apps.yaml`.

Rate override is used to set the specific date and time period where your rates are different, e.g. an Octopus Power Up event (zero rate for an hour or two),
or the British Gas half-price electricity on Sundays.

Overrides are meant for events and adjustments on top of your tariff, not for describing the tariff itself.
Set your normal day-to-day rates with [rate bands](#rate-bands-to-manually-configure-energy-rates) (or the Octopus integration/URL) and use overrides only for the periods that differ.
Some features measure prices against your normal tariff with overrides left out: for example the
[marginal cost cheap/moderate sensors](output-data.md#cheapmoderate-binary-sensors), so a free Power Up event entered as an override
does not stop other slots reading as cheap.

Unfortunately, there aren't any API's available to feed this information automatically into Predbat so you will have to define your own input controls and use the [Predbat Manual API](manual-api.md#example-solution-to-over-ride-predicted-house-load),
or edit `apps.yaml` manually to set the appropriate rate over-ride dates and times:

```yaml
  rates_import_override:
    - date: "YYYY-MM-DD"
      start: "HH:MM:SS"
      end: "HH:MM:SS"
      rate: pence
  rates_export_override:
    - date: "YYYY-MM-DD"
      start: "HH:MM:SS"
      end: "HH:MM:SS"
      rate: pence
```

Optionally you can add a predicted load scaling factor for these periods using **load_scaling**, for example:

```yaml
  rates_import_override:
    - date: '2024-01-21'
      start: '17:30:00'
      end: '18:30:00'
      rate: 150
      load_scaling: 0.8
```

This instructs Predbat that during a 1-hour period at 5:30-6:30pm on 21st of Jan set the import rate to 150p and assume our load will be 80% of normal (20% lower).

You can also make relative adjustments to your energy rates, e.g. if you want to avoid exporting during peak periods to improve your energy
Power Down event results you could make a relative adjustment to your export rates using **rate_increment**.
The reason not to just set **rate** is that when an energy saving event is active you do not want to ignore the higher export rate that is automatically provided by Octopus.

In this example we subtract 10p from our export rate during the period that Power Down event normally fall within and thus steer Predbat away from
force exporting during that time. The Power Down event will still work correctly as a 10p adjustment on rates >100p will have little/no impact.

```yaml
  rates_export_override:
    - start: '17:00:00'
      end: '19:00:00'
      rate_increment: -10
```

You can also use a similar but opposite approach of setting a positive export rate_increment to encourage Predbat to discharge the battery at certain time periods.

If you have a very low overnight rate (such as Octopus Go) and want to ensure your battery is discharged just before the low rate period,
but you don't want to risk the battery running out too early (and importing at a higher rate),
you can add a rate export override for the period you want to discharge just before the low rate period:

```yaml
  rates_export_override:
    - start: '22:30:00'
      end: '23:30:00'
      rate_increment: 10
```

You can also define an import_rate_override with start and end times and only load_scaling (without a rate_increment or rate), e.g. if you just want to apply load scaling to certain defined periods.

- **date** is optional and if specified must be in the date format of "YYYY-MM-DD" e.g. "2023-09-09".
If a date is specified then the rate override applies to that specific date, otherwise, it applies to all dates
- **start** and **end** must be specified in "HH:MM:SS" time format e.g. "12:30:00"
- **load_scaling** is an optional percentage change factor in house load for the period - 1.0 would be no change, 0.8 is 80% of nominal house load,
2.0 would be a 100% increase (i.e. 2x) on normal historic house load
- **rate** is an optional figure in pence to override the rate for the specific period
- **rate_increment** is optional and is the number of pence to add (or subtract) to the reported energy rates during this period

## Rate offsets

If you are on an Agile or Tracker tariff you can tune future unknown energy rates by adjusting the entities **input_number.predbat_metric_future_rate_offset_import** (*expert mode*)
and **input_number.predbat_metric_future_rate_offset_export** (*expert mode*) inside Home Assistant to set the predicted offset for future unknown rates.

## Future Agile energy rates

In the energy market, it's possible to calculate the Octopus Agile rates from around 10am UK time using public data, you can
enable this in `apps.yaml` for Import, Export or both. This will approximate the next day's rates based on the spot prices.
The approximation is only used until the real Octopus Agile rates are released around 4pm.

- **futurerate_url** - URL of future energy market prices; this should not normally need to be changed
- **futurerate_adjust_import** and **futurerate_adjust_export** - Whether tomorrow's predicted import or export prices should be adjusted based on energy market prices or not.
  Set these depending on whether you have an Agile tariff for import, export or both.
- **futurerate_adjust_auto** - When set to `true`, Predbat will automatically detect whether you are on an Agile tariff using the sensor attributes from
  the [Octopus Energy integration](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy) or Predbat's built-in Octopus Component
  (configured via `metric_octopus_import` / `metric_octopus_export`). If neither import nor export is detected as Agile, future rate fetching is skipped entirely.
  If at least one is Agile, Predbat fetches future rates and automatically calibrates only the Agile rates, overriding the manual `futurerate_adjust_import` and
  `futurerate_adjust_export` settings.
- **futurerate_peak_start** and **futurerate_peak_end** - during the peak period Octopus applies an additional peak-rate price adjustment.
These configuration items enable the peak-rate hours to be adjusted

CAUTION: You may violate the terms and conditions of the Nordpool site if you use this data and as such the authors of
Predbat accepts no responsibility for any violations:

<https://www.nordpoolgroup.com/en/About-us/terms-and-conditions-for-useofwebsite/>

```yaml
  futurerate_url: 'https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices?date=DATE&market=N2EX_DayAhead&deliveryArea=UK&currency=GBP'
  futurerate_adjust_auto: true
  futurerate_peak_start: "16:00:00"
  futurerate_peak_end: "19:00:00"
```

Or, if you prefer to set import/export calibration manually rather than auto-detecting:

```yaml
  futurerate_url: 'https://dataportal-api.nordpoolgroup.com/api/DayAheadPrices?date=DATE&market=N2EX_DayAhead&deliveryArea=UK&currency=GBP'
  futurerate_adjust_import: true
  futurerate_adjust_export: false
  futurerate_peak_start: "16:00:00"
  futurerate_peak_end: "19:00:00"
```

### AgilePredict forecast

Nord Pool day-ahead prices only reach the end of tomorrow, and only once the day-ahead auction has run (late morning UK time).
[AgilePredict](https://agilepredict.com) publishes a forecast of Octopus Agile prices for each region up to 14 days ahead, so it can also fill the
hours that neither Octopus nor Nord Pool has published yet - for example the second day of the plan before 4pm.

- **futurerate_agilepredict** - When `true`, Predbat fetches the AgilePredict forecast and uses it for any future minute that has no published Agile
  rate and no Nord Pool price. Published rates always take priority, then Nord Pool prices (if `futurerate_url` is set), then the forecast.
  It uses the same `futurerate_adjust_import`, `futurerate_adjust_export` and `futurerate_adjust_auto` settings to decide whether to apply the
  forecast to import, export or both. The forecast is already in Agile prices so it is not calibrated.
- **futurerate_agilepredict_region** - Optional Octopus region letter (A-P). By default the region is taken from the end of the Octopus tariff
  code of `metric_octopus_import` (or `metric_octopus_export`).
- **futurerate_agilepredict_url** - Optional, overrides the AgilePredict API address (default `https://prices.fly.dev/api/`).

```yaml
  futurerate_agilepredict: true
  futurerate_adjust_auto: true
```

Predbat fetches the next five days of the forecast and caches it for three hours. AgilePredict is a free community service, so please do not poll it more often.
AgilePredict also gives a low and high price around each forecast price. Predbat shows that range on the [Rates chart](web-interface.md) for the minutes the forecast fills,
and in the `results_range` attribute of `predbat.rates` / `predbat.rates_export`; it is not used for planning.
The forecast is only applied to your Agile import/export rates, not to gas or to tariffs being compared.

## Axle VPP

[Axle in the UK](https://vpp.axle.energy/landing) provide a Virtual Power Plant (VPP) service to the National Grid. In times of strain in the energy grid, Axle will command inverters to export, and in return you get paid £1/kWh.

If you sign up to the Axle VPP service (currently only available for Fox, GivEnergy and SigEnergy inverters), Predbat can automatically retrieve details of the Axle event and include the necessary export within the Predbat plan.

You should sign up for the Axle 'Events Only' service, not 'Full Control' which provides a service similar to Predbat (except not as good of course !)

Once signed up to Axle, Predbat's [Axle Energy VPP component](https://springfall2008.github.io/batpred/components-energy/#axle-energy-vpp-axle) polls the Axle API to obtain details of future events and add Axle event details to **binary_sensor.predbat_axle_event**.

During an Axle export event, **axle_pence_per_kwh** is added to both your export rate and your import rate for the event period. This reflects that importing (charging) instead of exporting during the event carries the same opportunity cost as missing out on the payment, so Predbat will not plan to charge cheaply through an event just because your normal import rate happens to be low at that time.

The same boost is applied to every tariff in the [tariff comparison](compare.md#running-a-comparison), so an Axle event doesn't make your current tariff look better than the others.

The following configuration options for the Axle VPP can be set in `apps.yaml`:

- **axle_api_key** - Sets your API key to communicate with the Axle Energy VPP (Virtual Power Plant) service
- **axle_pence_per_kwh** - Sets the payment rate in pence per kWh for Axle Energy VPP events (optional, default: 100)
- **axle_automatic** - When `true` (default) Predbat will automatically use **binary_sensor.predbat_axle_event** to record details of current and historic Axle events
- **axle_session** - Optional, enables you to manually configure the Axle binary sensor name if you don't wish to use the Predbat default name
- **axle_control** - Optional, when set to `true` will set Predbat into Read-Only mode for the duration of the Axle session so Axle can control your inverter. The Predbat status will show "Read-Only (Axle)" when this is active in an Axle session.
Defaults to `false` so Predbat will control export of your inverter according to the Axle event details.

To use the Axle VPP service only **axle_api_key** is required to be configured in `apps.yaml`, the other configuration options are optional.

Energy usage during an event:

- **input_number.predbat_load_scaling_saving** is applied to scale your predicted load for Axle export events.
- **input_number.predbat_load_scaling_free** is applied to scale your predicted load for Axle import events.

## Grid Carbon intensity

Predbat can also track Carbon intensity by linking it to an integration which provides this data.

### UK Grid Carbon intensity

The National Grid provides an API to access this; you can have Predbat fetch it directly by entering your postcode in `apps.yaml`:

```yaml
  # Carbon Intensity data from National grid
  carbon_postcode: 'SW1 5NA'
  carbon_automatic: true
```

NB: The postcode must be formatted as just the outward code (e.g. 'SW1') or a full postcode including a single space between the outward and inward codes (e.g. 'SW1 5NA'). The National Grid API that Predbat uses only requires the outward code part, and if it doesn't recognise your postcode, try another nearby postcode.

This direct connection will also set **sensor.predbat_carbon_intensity** with the current carbon data.

By enabling **switch.predbat_carbon_enable** you can view Carbon Intensity [in the Predbat plan](predbat-plan-card.md).

Predbat can also [optimise your grid charging based on the Carbon footprint](customisation.md#battery-margins-and-metrics-options) by setting **input_number.predbat_carbon_metric**.

![image](https://github.com/springfall2008/batpred/assets/48591903/292c6625-412a-420a-9bd4-df68a937e93c)

### UK Grid Carbon intensity (HA Integration)

If you prefer you can instead install the Carbon Intensity integration <https://github.com/jscruz/sensor.carbon_intensity_uk>.

Once the integration is active, update `apps.yaml` to link Predbat to the Carbon intensity sensor:

```yaml
  # Carbon Intensity data from National grid
  carbon_intensity: 're:(sensor.carbon_intensity_uk_sensor)'
```

## Export energy budget

Some prosumer schemes only let a household sell energy its own PV produced - for example Poland,
where energy bought from the grid to be stored may not be resold without a licence. Predbat can plan
battery exports within such a rule. Set in `apps.yaml`:

```yaml
  export_budget_mode: pv_origin   # off (default) | pv_origin | pv_equivalent
  # export_budget_cap_kwh: 7.1    # defaults to the battery size
```

- **pv_origin**: Predbat tracks how much of the stored energy came from PV and how much from the
  grid. Charging counts as PV up to the PV produced at the time, the rest as grid. Energy the house
  (and car, iBoost) uses comes from the grid part first, even while PV is exported; only the PV part
  may be force exported. Every kWh that reaches the grid is PV, sent directly or stored first, and
  grid energy is only ever used on site. Use this where the rule is "only PV energy may be sold" and
  storing grid energy for your own use is allowed.

  `export_budget_cap_kwh` (default the battery size) caps the PV part: stored PV beyond it counts as
  grid energy, which runs the house but is never force exported. Use it when you may export no more
  than a smaller battery could hold, for example after enlarging the battery but before the grid
  operator has approved exporting from the larger one: with a 14 kWh battery and the cap at 7.1, at
  most 7.1 kWh of stored PV is exportable at any time. PV charging the battery again later tops it up
  to the cap again.

  For example (ignoring losses), the battery charges 5 kWh from the grid while PV makes 5 kWh and the
  house uses 5 kWh. The 5 kWh stored counts as PV and the house is deemed to have used the grid energy,
  so the battery may export those 5 kWh later. Over the whole period 5 kWh was imported and used on
  site, and the 5 kWh exported equals the PV produced. Had the battery charged 5 kWh from the grid at
  night with no PV, that energy would be grid part: it can run the house but is never force exported.
- **pv_equivalent**: a credit bucket that all PV production fills (including PV the house uses) and
  every kWh exported drains. The battery may force export while the bucket has credit. Direct PV
  surplus export is never limited and doesn't reduce the credit, because the PV it sends out is added
  and removed in the same step; only battery export draws the credit down. `export_budget_cap_kwh` (default the
  battery size) caps how much credit is carried over. This can sell grid-charged energy when the
  bucket has credit, so it is the less strict reading.

Only battery-to-grid export is limited; PV surplus export and grid charging for your own use are not.
When the budget runs out during an export window the battery keeps covering the house and only the
export stops. Manual forced exports are limited too; set the mode to `off` to export without it.
Freeze exports are not limited. They normally export only PV, but if your inverter leaks some battery power
during one ([inverter_freeze_export_discharge_rate](apps-yaml-inverter.md#inverter_freeze_export_discharge_rate)), Predbat can't stop that leak.
Whatever part of it reaches the grid is taken off the budget, so later forced exports get less, and is included in
`planned_battery_export_kwh`, but it can go past the budget when none is left. Turn off
**switch.predbat_set_export_freeze** if that matters for your scheme.
Because the inverter exports at full power down to a window's target SoC, every cycle Predbat raises
the target of the export running now to at least the measured SoC minus the energy the budget still
allows (rounded up to a whole percent).

Each cycle Predbat replays up to the last 7 days of `pv_today`, `export_today` and `import_today` history and
the house load history it uses for load prediction (from `load_today`, after Predbat's own corrections) to
find where the budget stands. It uses the history already loaded for load prediction, so the replay is shorter
when [days_previous](apps-yaml.md#days_previous) covers fewer days (`history_steps` on the sensor shows how
many 5 minute steps were replayed). For `pv_origin` it also reads 7 days of the battery's `soc_percent` (or
`soc_kw`) history, so conversion losses are not mistaken for PV charge; without that history it estimates the
battery flow and logs a warning. It publishes `predbat.export_budget` (exportable kWh now, with
`planned_battery_export_kwh` and `noncompliant_export_kwh` - export in the replayed history the rule would not
have allowed). Its `results` attribute holds the budget over the best plan in the same format as
`predbat.soc_kw_best`, so it can be charted next to the planned SoC. All its attributes are listed in [Output
data](output-data.md#export-energy-budget-data).

The annual and What If projections don't read this setting: they plan as if it were `off`, so with a budget they
can show more battery export income than your scheme allows.

This is a planning aid, not legal advice. Check the rules that apply to you.
