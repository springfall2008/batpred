# Comparing Energy Tariffs

While it is quite easy to go off and compare your historical usage against various energy tariffs with existing apps, it is much harder to perform a what-if analysis
as the way you control your battery would be different depending on the tariff.

For this reason, Predbat offers an energy rate comparison to allow you to know if you are on the best available tariff or when it might be time to switch.

Once you have given Predbat a list of tariffs that you want to compare then it will update its predictions daily and keep a history of these over time.

If you do decide to switch to Octopus Energy after using this feature please consider using my referral link so we can both save some money: <https://share.octopus.energy/jolly-eel-176>

It's recommended to watch the [YouTube video on Energy tariff comparison](https://youtu.be/qOG7nxHJKaE) as this explains the feature in more detail and what the different columns of the comparison mean.

## Limitations

Keep in mind this is an approximation of costs for the following 24-hour period and the reality could be different. In particular, car charging costs are unlikely to reflect the true picture as it will only be planned after you plug in.
Smart tariffs like Octopus Intelligent Go can give you extra cheap car slots, and Octopus Intelligent Flux where Octopus controls the charging/discharging, mean these tariffs cannot be predicted as accurately.

Solar Generation and House Load are by their nature forecast predictions and whilst Predbat tries to allow for the unknown variability in those predictions, the actual generation and house load will vary and so Predbat's plan for that day will in all likelihood be different.

Standing charges are not included in the comparison by default, as they are usually quite similar across tariffs and make little difference. If they vary a lot between the tariffs you are comparing, you can [include them](#including-standing-charges).

When changing tariffs, you should use your judgment, the Predbat Compare data is only a helpful guide.

## Configuring the tariff's to compare

First, you need to tell Predbat in `apps.yaml` which tariffs you want to compare, you should list all the tariffs you realistically might want to switch between, including your current tariff to act as a baseline.

Below is a suggestion of various Octopus tariff combinations (valid October 2025) against region A.
You will need to change **dno_region** to match your region code if you decide to use this template - see list of [Electricity region codes](https://energy-stats.uk/dno-region-codes-explained/).

From time to time Octopus change and withdraw their tariffs so the URL's the compare function uses might stop working.<BR>
A full list of available Octopus products is at <https://api.oegb-kraken.energy/v1/products/>.

Octopus has moved its API from `api.octopus.energy` to `api.oegb-kraken.energy`, and the old address will stop working in due course.
If your URLs still use `api.octopus.energy`, Predbat fetches them from the new address for you and logs a reminder; change them to `api.oegb-kraken.energy` when convenient.

If you view this page, search for the tariff by name, then copy the URL it shows into a new tab.

E.g. <https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/>

Look through that page to find the right URL for usage charges in your DNO area

<https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/electricity-tariffs/E-1R-GO-VAR-22-10-14-A/standard-unit-rates>

(For area A)

Check the tariff results for the final URL, and in particular the *valid_from* and *valid_to* dates in the first few records returned.  These should be showing tariff prices for a few days in the future and for today.  If they do not, and the records are all for dates in the past then Octopus have expired the tariff and you'll need to repeat the process to find the correct tariff URL.

As well as [Octopus rate URLs](energy-rates.md#octopus-rates-url) you can use [manual rates](energy-rates.md#manually-over-riding-energy-rates), [Octopus integration rates](energy-rates.md#configuring-predbat-to-use-the-octopus-energy-integration),
[rates from any other supplier held in a sensor with raw_today/raw_tomorrow attributes](energy-rates.md#other-energy-spot-rate-sensor-integrations), [Energi Data service rates](energy-rates.md#energidataservice-integration) or [Stromligning rates](energy-rates.md#stromligning-integration).

Import and export rates can be configured separately.

If a tariff sets more than one of these for the same side (import or export), Predbat uses the same order as for your main rates - see [Which rate source is used](energy-rates.md#which-rate-source-is-used).

Each tariff must be given an ID which will be used to create a sensor to track predicted cost over time, the full name is used in the description of that sensor and on the web page.
Use only lowercase alphanumeric characters and underscores in the ID - see [Comparison sensors](#comparison-sensors) below for what Predbat does with anything else.

If you do not set an import or export rate for a particular tariff then your existing energy rates will be used.

```yaml
  # Tariff comparison feature
  #
  # Adjust this list to the tariffs you want to compare, include your current tariff also
  # DNO region code (see https://energy-stats.uk/dno-region-codes-explained/)
  dno_region: "A"
  compare_list:
    - id: 'current'
      name: 'Current Tariff'
    - id: 'cap_seg'
      name: 'Price cap import/SEG export'
      rates_import:
        - rate: 24.86
      rates_export:
        - rate: 4.1
    - id: 'eon_next_drive'
      name: 'Eon Next Drive import/Fixed export'
      rates_import:
        - rate: 6.7
          start: "00:00:00"
          end: "07:00:00"
        - rate: 24.86
          start: "07:00:00"
          end: "00:00:00"
      rates_export:
        - rate: 16.5
    - id: 'igo_fixed'
      name: 'Intelligent GO import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/INTELLI-VAR-24-10-29/electricity-tariffs/E-1R-INTELLI-VAR-24-10-29-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
    - id: 'igo_agile'
      name: 'Intelligent GO import/Agile export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/INTELLI-VAR-24-10-29/electricity-tariffs/E-1R-INTELLI-VAR-24-10-29-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-OUTGOING-19-05-13/electricity-tariffs/E-1R-AGILE-OUTGOING-19-05-13-{dno_region}/standard-unit-rates/'
    - id: 'go_fixed'
      name: 'GO import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/electricity-tariffs/E-1R-GO-VAR-22-10-14-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
    - id: 'go_agile'
      name: 'GO import/Agile export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/GO-VAR-22-10-14/electricity-tariffs/E-1R-GO-VAR-22-10-14-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-OUTGOING-19-05-13/electricity-tariffs/E-1R-AGILE-OUTGOING-19-05-13-{dno_region}/standard-unit-rates/'
    - id: 'agile_fixed'
      name: 'Agile import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-24-10-01/electricity-tariffs/E-1R-AGILE-24-10-01-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
    - id: 'agile_agile'
      name: 'Agile import/Agile export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-24-10-01/electricity-tariffs/E-1R-AGILE-24-10-01-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-OUTGOING-19-05-13/electricity-tariffs/E-1R-AGILE-OUTGOING-19-05-13-{dno_region}/standard-unit-rates/'
    - id: 'flux'
      name: 'Flux import/Export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/FLUX-IMPORT-23-02-14/electricity-tariffs/E-1R-FLUX-IMPORT-23-02-14-{dno_region}/standard-unit-rates'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/FLUX-EXPORT-23-02-14/electricity-tariffs/E-1R-FLUX-EXPORT-23-02-14-{dno_region}/standard-unit-rates'
    - id: 'cosy_fixed'
      name: 'Cosy import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/COSY-22-12-08/electricity-tariffs/E-1R-COSY-22-12-08-{dno_region}/standard-unit-rates'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
    - id: 'cosy_agile'
      name: 'Cosy import/Agile export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/COSY-22-12-08/electricity-tariffs/E-1R-COSY-22-12-08-{dno_region}/standard-unit-rates'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-OUTGOING-19-05-13/electricity-tariffs/E-1R-AGILE-OUTGOING-19-05-13-{dno_region}/standard-unit-rates/'
    - id: 'snug_fixed'
      name: 'Snug import/Fixed export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/SNUG-24-11-07/electricity-tariffs/E-1R-SNUG-24-11-07-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/OUTGOING-VAR-24-10-26/electricity-tariffs/E-1R-OUTGOING-VAR-24-10-26-{dno_region}/standard-unit-rates/'
    - id: 'iflux'
      name: 'Intelligent Flux import/export'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/INTELLI-FLUX-IMPORT-23-07-14/electricity-tariffs/E-1R-INTELLI-FLUX-IMPORT-23-07-14-{dno_region}/standard-unit-rates/'
      rates_export_octopus_url: 'https://api.oegb-kraken.energy/v1/products/INTELLI-FLUX-IMPORT-23-07-14/electricity-tariffs/E-1R-INTELLI-FLUX-IMPORT-23-07-14-{dno_region}/standard-unit-rates/'
```

## Including standing charges

To include standing charges in the comparison, set **compare_standing_charge** to `True` in `apps.yaml` (the default is `False`),
and give each tariff whose standing charge differs from yours its own **metric_standing_charge**:

```yaml
  compare_standing_charge: True
  compare_list:
    - id: 'current'
      name: 'Current Tariff'
    - id: 'low_standing'
      name: 'Low standing charge, higher rate'
      metric_standing_charge: 0.25
      rates_import:
        - rate: 29.5
    - id: 'free_midday'
      name: 'Free midday import, high standing charge'
      metric_standing_charge: 1.10
      rates_import:
        - rate: 0
          start: "11:00:00"
          end: "14:00:00"
        - rate: 32.0
          start: "14:00:00"
          end: "11:00:00"
```

- The standing charge is per day in the major currency unit (pounds, euros, etc), so `0.25` is 25p. This is the same as the main `metric_standing_charge` setting, but not the same as the rates, which are in pence.
- It can also be the name of a sensor that holds the standing charge.
- A tariff without its own `metric_standing_charge` uses your current standing charge, from the main `metric_standing_charge` setting. Predbat does not look up the standing charge for an Octopus rates URL, so enter it yourself.
- A `metric_standing_charge` in a tariff has no effect unless `compare_standing_charge` is `True`.

One day's standing charge is added to the True cost, Cost and Cost 10% of each tariff, so it counts towards which tariff is marked as the best.
The plans lower down the Compare page include it too, in the 00:00 slot as in the [Predbat plan](predbat-plan-card.md). It does not change what is planned for a tariff.
The amount added is in the `standing_charge` attribute of the [comparison sensor](#comparison-sensors), in pence.

The 'Actual' line on the Compare chart always includes your standing charge, so this option also puts the tariffs on the same basis as that line.
Results already on the charts are not recalculated, so expect a step on the day you turn it on.

## Running a comparison

By default, the comparison will be run at Midnight every night and saved for the entire day.

You can view the comparison on the [Predbat web interface](web-interface.md#compare-view) under the 'Compare' view.

You can manually trigger a new comparison by hitting the 'Compare now' button, or by turning on **switch.predbat_compare_active**.

When a compare is running **switch.predbat_compare_active** will be turned on, otherwise it will be off.

Predbat will highlight which tariff may be the best cost-wise for the next 24-hour period based on the plan optimisation metrics you have defined.
The metric includes the value of the contents of your battery and iBoost that has been diverted during this period.

The predicted cost is also shown, but keep in mind ending the day with an empty battery may be cheaper today but cost more tomorrow.

A tariff whose rates match the ones you are on now is marked **Existing**. The match is made against your underlying tariff, so a saving session,
free electricity session, Axle event or Intelligent dispatch does not stop your own tariff being recognised, and neither does a
`rates_import_override`/`rates_export_override` or manual rate override on the live rates.

Axle VPP events are applied to every tariff in the comparison, because Axle is independent of your energy supplier: on an event day the
event payment is added to each compared tariff's rates for the event period, as it is to your own (see [Axle VPP](energy-rates.md#axle-vpp)).
Octopus saving sessions, free electricity sessions and Intelligent dispatch slots are specific to your current tariff, so they are only
applied to your own rates and to a compared tariff that reuses them.

![image](images/web-interface-compare-view.png)

## Comparison sensors

For each tariff a new sensor is created in Home Assistant called **predbat.compare_tariff_id** where **id** is the ID name you entered above in `apps.yaml`. This sensor will track the cost as its main value and many details about the prediction in its attributes.

Home Assistant only allows lowercase letters, digits and single underscores in an entity name, so Predbat converts the ID before using it:
it is lowercased, any run of other characters (slashes, spaces, commas, hyphens) becomes a single underscore, and leading and trailing underscores are removed.
For example an ID of `IGO/Prime` publishes to **predbat.compare_tariff_igo_prime**.
An ID that leaves nothing behind at all (for example `///`) is skipped with a warning in the Predbat log.
Writing the ID in that form yourself - lowercase, words separated by single underscores - keeps the entity name the same as the ID.

Because the conversion folds several characters into one underscore, two different IDs can end up wanting the same sensor - `IGO/Prime` and `IGO Prime`
both become **predbat.compare_tariff_igo_prime**. Only the first of them is published, and a warning naming both IDs is written to the Predbat log;
rename one of them so each tariff gets its own sensor and its own history.

If a tariff can't be set up, for example because of a mistake in its `rates_import` or because its rates can't be fetched, the comparison carries on with the other tariffs.
The failed tariff's sensor reads `unknown` and the Compare tab shows no figures for it, although its earlier history is kept, until a later comparison of it works.
The reason is shown in **predbat.status** and in the Predbat log.

You can create charts from these sensors to show how the different tariffs compare on a daily basis.

The day-by-day history on the Compare tab is read back from Home Assistant's recorded history of these sensors, so they must be kept by the recorder.
If you have added a `recorder:` filter that excludes the `predbat` domain, include them again with an `entity_globs` entry of `predbat.compare_tariff_*`
(see the [recorder example in the FAQ](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log)), otherwise the Compare tab will only ever show the most recent run.

![image](https://github.com/user-attachments/assets/6d5c30f6-822f-4d9c-b4a6-701c0b676c61)

## Stored comparison results - comparisons.yaml

The result of the last comparison for every tariff is written to `comparisons.yaml`, which Predbat keeps in the same directory as your `apps.yaml`.
It is written each time a tariff finishes being compared and is read back when Predbat starts, which is what allows the Compare web page and the
comparison sensors to show yesterday's figures straight away rather than being blank until the next comparison runs.

The file holds a single `comparisons:` dictionary keyed by the tariff ID from `compare_list`. Each entry is the outcome of that tariff's last
scenario - the predicted `cost`, `metric`, `import_kwh`, `export_kwh`, the ending `soc`, the `date` it was computed, the `entity_id` it was
published to, and the rendered `html` of that tariff's plan. The starting SoC (`soc_start`) is also kept so a repeated comparison on the same day
starts from the same point, and yesterday's ending SoC carries into today.

If a tariff could not be set up, its entry keeps only its name, its `entity_id` and `best` set to false. Its old figures are dropped so that they are not compared with today's costs,
and its next comparison starts from your battery's actual SoC at midnight, as it does for a new tariff.

You do not need to edit this file, and nothing is lost by deleting it - the next comparison run simply recreates it, though the Compare page will
be empty until then. Predbat discards stored results whose tariff ID is no longer listed in `compare_list`, so when you rename or remove a tariff in
`apps.yaml` its old result stops being published as soon as Predbat restarts, and drops out of the file the next time a comparison is run.
Renaming an ID in a way that does not change the sensor name (for example only changing its capitalisation) moves the stored result to the new ID
rather than discarding it, since it is still the same sensor being published, and yesterday's ending SoC still carries into today's comparison.

Removing or commenting out the whole `compare_list` block is treated as compare not being configured rather than as every tariff having been removed,
so the stored results are kept in that case and are published once more each time Predbat starts. Delete `comparisons.yaml` as well if you want those
sensors to stop being written altogether. Stored results are likewise kept, rather than all discarded, while no entry in `compare_list` has an ID that
can be used (every ID missing, or like `///`).

## Overriding Predbat configuration per tariff

You can override any standard Predbat configuration setting for a specific tariff comparison using the `config:` block in `apps.yaml`.
This configuration override is applied before the comparison scenario is run and is used to model that scenario.

For example, to model a tariff combined with a higher minimum SoC target:

```yaml
    - id: 'agile_high_soc'
      name: 'Agile with higher SoC floor'
      rates_import_octopus_url: 'https://api.oegb-kraken.energy/v1/products/AGILE-24-10-01/electricity-tariffs/E-1R-AGILE-24-10-01-{dno_region}/standard-unit-rates/'
      config:
        best_soc_min: 2.0
```

## Modelling a different battery or inverter

You can model what your costs would look like with a **different battery size, charge rate, or inverter limit** using the hardware override keys.
These are applied after live inverter data is fetched, so they fully replace the real hardware values for the duration of the comparison scenario.

All five keys are optional and can be combined freely:

| Key | Description | Unit |
| ----- | ------------- | ------ |
| `override_soc_max_kwh` | Battery usable capacity | kWh |
| `override_battery_rate_max_charge_kw` | Maximum battery charge rate | kW |
| `override_battery_rate_max_discharge_kw` | Maximum battery discharge rate | kW |
| `override_battery_rate_max_export_kw` | Maximum battery discharge rate during export (force export) windows | kW |
| `override_inverter_limit_kw` | AC inverter output limit | kW |

These values replace the totals Predbat sums across **all** of your inverters, so on a multi-inverter system enter the
combined figure rather than a single inverter's rating.

When `override_soc_max_kwh` is set the starting SoC is automatically clamped to the new capacity if needed.

Predbat uses a separate rate during export windows, so if you only set `override_battery_rate_max_discharge_kw` then the
export rate follows it automatically. Set `override_battery_rate_max_export_kw` as well whenever you want the export-window
rate to differ from the discharge rate in either direction — for example an inverter that exports more slowly than it
discharges, or an AC-coupled retrofit that exports faster.

Your grid export limit (`export_limit` in `apps.yaml`) is **not** changed by these keys, since the property's grid
connection does not change when you swap the inverter. If your export is capped by the grid connection rather than by the
inverter, raising the override rates will not increase the modelled export.

The modelled battery draw is also capped by the inverter limit, so a discharge or export override above the real inverter
limit has no effect unless you raise `override_inverter_limit_kw` as well.

**Example — evaluating a battery upgrade from 10 kWh to 20 kWh:**

```yaml
    - id: 'current'
      name: 'Current setup'
    - id: 'double_battery'
      name: '20kWh battery upgrade'
      override_soc_max_kwh: 20.0
      override_battery_rate_max_charge_kw: 5.0
      override_battery_rate_max_discharge_kw: 5.0
      override_inverter_limit_kw: 7.5
```

This lets you predict whether investing in a larger battery (or faster inverter) would pay back based on your actual usage and your current tariff.
