# Web Interface

The Predbat Web Interface provides an easy to use way to see and change different aspects of your Predbat system including viewing the current plan, adjusting the configuration, viewing the charts, checking your apps.yaml and viewing the logfiles.

The modern Plan view, the Overview clock, the Dashboard's control failures, the Entities view and the charts show times in Predbat’s configured time zone (`timezone`), even when you travel. If the plan omits the time zone or your browser does not recognise it, they use your browser’s time zone. The Savings and Battery degradation charts show calendar dates, which don’t depend on a time zone. Overrides still use the local time recorded in the selected plan slot.

![image](images/web-interface-plan-view.png)

## Accessing the Web Interface

If you are running the Predbat app then the Predbat Web Interface can be accessed by clicking 'Open Web UI' on the app screen (arrowed):

![image](images/predbat-addon-web-interface.png)

You can also turn on the 'Show in sidebar' option (circled) to have direct access to the web interface from the Home Assistant side bar.

Another option is to include a link on your dashboard using an entities card:

```yaml
  - type: entities
    entities:
      - type: weblink
        name: Predbat web interface
        url: /hassio/ingress/6adb4f0d_predbat
        icon: mdi:bat
```

If you are not using the Predbat app then you may be able to access the Web Interface directly on port 5052 (e.g. with a Docker Container or native on your Linux/MAC).  The port number can be changed by setting [web_port in apps.yaml](apps-yaml.md#web-interface).

You can optionally require a login for the pages that change settings by setting `web_username` and `web_password` in apps.yaml, see [Web interface in apps.yaml](apps-yaml.md#web-interface). If you do not use the web interface at all you can turn it off with `web_enable: false`.

**Note:** The Predbat web interface will not work with the AppDaemon or the Predbat-appdaemon installation methods.

## Web Interface Views

A number of different views of Predbat are available and you can change your view using the top menu bar.

Some views reload themselves to stay current: Config, Discovery and Components every minute, and Plan, Charts, Apps and Compare every 5 minutes.
They only reload while the browser tab is visible, and first check that Predbat answers.
If it doesn't (usually because the Home Assistant session ended while the tab was in the background), the page stays as it is and shows **Predbat could not be reached** with a **Reload** button.
Click **Reload** to reload the whole Home Assistant page, which starts a new session; the page also reloads by itself once Predbat answers again.
The modern interface shows the same **Reload** button on its warning when it can't refresh its data. It also stops polling Predbat while its tab is hidden, and refreshes as soon as you return to it.

### Dash View

The initial view is the Dash view which gives a summary of Predbat's status and mode, some easy-to-access debug options (see below), a power flow diagram showing power flowing in and out of your home, a text summary of Predbat's plan, and then all the output entities that Predbat creates.

![image](images/web-interface-dash-view.png)

The power flow diagram shows the PV, battery, grid and house, with animated arrows whose speed reflects how much power is flowing.
A car is also shown if you have set [car_charging_power](car-charging.md#configure-appsyaml-for-your-car-charging) in `apps.yaml` (this is automatic for the supported charger integrations).
If **switch.predbat_car_energy_reported_load** is on (the default) then your charger sits inside the house CT clamp, so the car is drawn as being fed from the House
and its power is subtracted from the House figure, which then shows the rest of your household load rather than counting the car twice.
If the switch is off then the charger is outside the clamp and its power was never in your house load reading, so the car is drawn as being fed from the Grid and the House figure is shown as it is read.
These flow paths are representative of the configured connections; individual energy sources and routes are estimates, not direct measurements.

In the classic interface, the Debug panel provides easy access to a number of files that are useful in diagnosing a problem and are usually required if you raise a [Predbat GitHub issue](https://github.com/springfall2008/batpred/issues):

- **Download apps.yaml** - provides a link to download your [apps.yaml file](apps-yaml.md). This is useful to identify issues with your Predbat configuration
- **Create predbat_debug.yaml** - downloads `predbat_debug.yaml.txt` with your Predbat Home Assistant configuration, all input settings and all output data, including the current HTML plan and the `best_*` entities.
  Developers can use this file to reproduce bugs and diagnose configuration issues. Predbat redacts confidential information such as Solcast and GECloud API keys.
- **Download predbat.log** - provides a link to download the current [Predbat logfile](output-data.md#predbat-logfile) which contains progress and any error messages that occur whilst Predbat is running
- **Download predbat_plan.html** - provides a link to download the current [Predbat HTML plan](output-data.md#viewing-the-predbat-plan)
- **History** - a **Download recent** link that downloads the 16 most recent automatically-captured [debug history snapshots](customisation.md#debug-history) as a single gzip tarball (`predbat_debug_history.tgz.dmp` - open with `tar xzf predbat_debug_history.tgz.dmp`; the `.dmp` keeps browsers from unpacking it on download, which would push it past GitHub's attachment limit), the same as `predbat_debug.yaml` above but covering a window of earlier points in time, without needing debug mode. Individual snapshots for a specific plan time slot can also be downloaded from the **Debug** column on the plan's [History view](#plan-view).

Note that GitHub does not accept .yaml file attachments. The debug file download arrives already named `predbat_debug.yaml.txt`, so it can be attached to an issue as-is, but a downloaded apps.yaml still needs renaming, e.g. to `apps.txt`, before GitHub will take it.

Underneath the Debug panel is the Power Flow diagram.  The Power Flow gives an 'instantaneous Power' snapshot of your PV generation, Battery charge/discharge, Grid import/export and House consumption using the **power_xx** entities defined in `apps.yaml`.

Note these are a snapshot view of what is happening right now on your inverter and are not the same as the
'Energy Today' sensors in `apps.yaml` (load_today, import_today, export_today and pv_today) which give accumulated energy so far today and for the days_previous days history.

Beneath that is the plan textual description panel which gives a brief summary of current battery level, forthcoming import rates, solar generation, planned charging, discharging and export activity.

In the classic interface, at the bottom of the view is the Predbat Entities panel which details all the other Predbat output entities, their current state and attributes. Any entity name can be clicked to swap to the [Entities view](#entities-view) for that entity.

### Metrics View

The Metrics view provides a dashboard giving an overview of Predbat internal metrics, including application health, plan status, battery state, energy totals, costs, savings and API status.
The dashboard auto-refreshes every 30 seconds and contains the following sections:

- **System Health** - shows a set of system health cards including confirming that Predbat is running, the configuration and plan are valid, how long since the last Predbat run, that there are no component errors and the amount of data history that Predbat is using.
The System Health row includes a **Data Age** card, showing how many days of historical load data (`load_today`) Predbat was able to retrieve from Home Assistant, going back from now. This is a measure of how much history is *available*, not how stale the latest reading is - a higher number generally means better load forecasting, since day-of-week weighted forecasts (the `days_previous` setting) need enough history to match against. The card is only flagged as a warning when the retrieved depth falls short of what your `days_previous` configuration actually needs (shown in the "need Xd" sub-label) - for example, if `days_previous` includes `7`, Predbat needs at least 7 days of history, and a shortfall usually means Home Assistant's recorder purged old data before Predbat could read it, or a load sensor is newly added.
- **Battery Status** - shows battery SoC doughnut and power meters for current battery charge, discharge, house load, PV, grid import and grid export
- **Energy Today** - shows total energy today for house load, grid import, grid export and PV generation
- **Cost & Savings** - shows electricity cost today and yesterday, and savings achieved yesterday from having solar and battery and from using predbat.
A cost is shown green when it is negative (your export earned more than your import cost) and uncoloured otherwise - a positive cost is normal, not an error.
A saving is shown green when it is positive and uncoloured otherwise. The PredBat saving here is adjusted for the value of the charge left in the battery at the end of the day, so a day that ends with a fuller battery is not counted against Predbat; it is the same figure as the `savings_yesterday_predbat` sensor. The running total in `savings_total_predbat` still adds up the unadjusted daily saving, so it will not always equal the sum of these daily figures.
The colour follows the figure as displayed, so an amount that rounds to 0.00 is never coloured.
The Cost and savings cards on the Modern UI Dashboard follow the same colour rules, and label the savings and actual cost as yesterday's figures. They show the same figures as this page, including the adjusted PredBat saving.
- **API & Solar Status** - shows API health (requests, failures and last call) made by Predbat to Axle, Solcast/Forecast.Solar, GivEnergy Cloud, Fox ESS Cloud, Solis Cloud, and Open Meteo (Temperature for LoadML). Data is only shown for components that are active, i.e. if Predbat is not using the GivEnergy Cloud integration, no API call metrics are shown.<BR>
Solar status shows Solcast API calls (Predbat Solcast direct only) and PV Calibration Scaling (worst day, best day and total)
- **Control Conflicts** - shows how many inverter settings were changed outside Predbat in the last 24 hours and which controls are being changed repeatedly (sustained controls), with a table of recent changes showing what Predbat set and what the setting now reads
- **Control Failures** - shows how many charge, export and freeze slots in the last 24 hours (and in total) the battery did not follow Predbat's command, with a table of recent failures - see [control failure data](output-data.md#control-failure-data). The Modern UI Dashboard shows the same figures under **Control failures**

### Plan View

This view provides an easy way to see what Predbat is planning for your battery/inverter. It displays the current Predbat plan in (by default) 30 minute segments showing import and export rates,
Predbat's planned state for the battery (charging, discharging, etc), predicted solar generation, predicted house load, car charging, cost, etc.

![image](images/web-interface-plan-view.png)

Buttons enable you to easily swap between 'Plan' which shows the current Predbat Plan from now going forwards, a 'History' view of the plan from Midnight yesterday up to now,
and 'Yesterday without Predbat' which is a simulated plan without any Predbat battery optimisation and an [assumed number of charging periods](apps-yaml-advanced.md#savings-max-charge-slots).
The starting battery SoC for this simulation is carried forward from the end of the previous day's 'Without Predbat' simulation (not the actual midnight SoC), so that the simulated
'without Predbat' universe remains self-consistent — i.e. if Predbat had not been running, the battery may have had a different SoC at midnight than it actually did.
This means the starting SoC shown in the 'Yesterday without Predbat' view can differ significantly from the 'History' view, which reflects what actually happened.

A time slot in the 'History' view where Predbat reported a warning or error is marked with 🚩 next to its state - the state shown is still the one Predbat carried out, and hovering over it names the problem.
A slot that was inside a [weather alert](apps-yaml-advanced.md#weather-alert-system) shows the same cloud with lightning as the plan does. Alerts are read from the recorded history of `sensor.predbat_alertfeed_status`.

A row of day buttons under the view buttons lets you look back over the last week as well as the default 'Yesterday + today' view. The older days are rebuilt once a day from what was recorded (and again when new billing arrives), and only as far back as Home Assistant's history (and your `days_previous` load history) reaches.

If Predbat reads your rates directly from Octopus or a Kraken supplier (EDF, E.ON Next), the 'History' view also shows what you were actually billed:

- A **Billed** column shows what your supplier billed for each slot. Hover over it to see the rate buckets the bill was split into - on Intelligent Octopus Go, for example, Home Low/Standard Rate and EV Low/Standard Rate. The column is shown on every History day, including today's slots; a dash means the supplier hasn't published that half hour yet. Billing usually appears one to two days later, and the view updates as soon as Predbat reads it. A billed figure isn't final straight away: the supplier can re-price a half hour it has already published (Octopus first bills an Intelligent Octopus Go dispatch outside the off-peak hours at the standard rate, then re-prices it at the EV rate a day or so later), so Predbat reads each day again once a day until it is five days old, and the Billed and Diff columns and the day's summary follow any revision.
- A **Diff** column shows the billed amount less Predbat's own Cost for the slot (left blank where Predbat recorded nothing for it, for example while it wasn't running): red when you were billed more than Predbat recorded, green when less. The standing charge is left out of both and shown separately: the Cost column includes the whole day's standing charge in the midnight slot, as the other plan views do, while the bill spreads it over every half hour, so the two are compared once for the day in the summary instead.
- A summary above the table gives the day's Predbat cost, billed cost and the difference, the import and export kWh Predbat recorded against the meter's, and both standing charges. It says how far the billing reaches and how many half hours before that are still missing (shown as a dash in the table), and only compares the slots that have been billed.
- A slot with an Octopus saving session, free electricity session, Axle event or a rate you overrode (a manual rate, or a rate override in apps.yaml) is marked with it, and a day that had one gets a dot on its day button - the bill won't show it the way Predbat priced it, so a difference there is expected. These are read from the recorded history of the saving session, free electricity and Axle event entities and of `binary_sensor.predbat_rate_override_import` / `_export`, so every day in the picker is marked. Rate overrides on older days are only marked from when those two sensors started recording. An entity with no recorded history yet is only read again every 50 minutes or so (longer if you raise `plan_interval_minutes` or `calculate_plan_every`), so the first event it records can take that long to be marked here.
- Octopus bills a Weekend Happy Hour's import at your normal rate and refunds it a day or two later as a "Weekend Happy Hour" credit on your account. Predbat reads those credits and pairs each with a Happy Hour you joined: it takes the one closest to the credit in billed cost, among those in the few days before the credit was posted. A credit only counts for the share of its Happy Hour that is in the comparison. The Billed cell of a Happy Hour slot is marked `*`, the summary shows the day's **Credits**, and the Difference is worked out after the credits. A Happy Hour whose credit hasn't been posted yet shows Credits as pending.
- Axle VPP events are paid by Axle, not by your supplier, so they aren't on the bill. Predbat adds an export event's price to its export rate (and, as a planning cost only, to its import rate), and takes an import event's price off its import rate. So its cost for an event slot is lower than the bill by about what Axle pays. The Billed cell of an Axle slot is marked `†`, and the summary shows **Axle (est.)**: Predbat's recorded kWh in each event at the event's price, giving back the import premium. Each slot's Diff and the day's Difference are worked out after it. This is an estimate: Axle's own settlement isn't read.
- Octopus saving sessions are rewarded in Octopoints, not money, so they aren't on the bill either. Predbat adds a joined session's price (its Octopoints per kWh over `octopus_saving_session_octopoints_per_penny`) to its import rate, and to its export rate when your export tariff pays; for a Power Up session it takes the price off both instead. The comparison leaves that price out: the Predbat cost, each slot's Diff and the day's Difference are at your tariff's rates alone. The Billed cell of a session slot is marked `§`. The summary shows **Saving session (est.)**: the Octopoints that price came to on Predbat's recorded kWh, and, for sessions wholly inside the compared slots, the Octopoints Octopus has awarded once it posts them. Each points figure, and each slot's in its `§` tooltip, comes with roughly what it is worth at that price (`745 pts, about £0.93`): a guide to their value, not money Octopus pays. The price is worked out with your current settings, so changing `octopus_saving_session_octopoints_per_penny` or `octopus_saving_session_rate` changes it for past days too. Octopus awards points for the import you cut against its own baseline, so the two can differ.
- If you have no export meter Predbat reads billing for, the comparison is made on import only (against Predbat's import cost) and the summary says so. If you do and a slot's export billing hasn't arrived yet (export is often published a day after import) or couldn't be read, Billed shows the slot's import charge marked 'import, export not billed yet', with no Diff, and the slot is left out of the summary until its export arrives.

Billing comes from your supplier's half-hourly cost estimate (the same data behind the usage graphs in their app), not the final bill, so expect it to differ from your statement by the odd penny. Predbat's Cost comes from your inverter's readings, so a big difference usually means a meter or reading mismatch - for example a car charger outside the inverter's CT clamp. Users who only get Octopus rates through the Home Assistant Octopus Energy integration, without `octopus_api_key` set in Predbat, don't get billing.

The 'History' view also shows a **Debug** column with a download link on any time slot that has an automatically-captured [debug history snapshot](customisation.md#debug-history) from around that time - useful for grabbing the real Predbat state from the moment something looked wrong, without needing to have had debug mode switched on in advance. In the modern interface the column only appears when at least one slot shown has a snapshot.

You can easily change Predbat's planned activity for a slot by clicking on the slot time, then selecting Manual Demand, Manual Charge, Manual Export, Manual Freeze Charge or Manual Freeze Export to set the activity.
If you have previously changed Predbat's planned activity for a slot, choose Clear to return Predbat to its planned activity.

To change several slots at once in the classic interface, click a slot time and choose **Batch select**, then click each further slot you want; each selected slot is outlined, and clicking a selected slot again removes it. To select a run of slots, choose **Select period** on the first slot and then click the last one. While batching, shift-click a slot to add every slot from the last one you clicked. Choose an action from the menu of the last slot you selected to apply it to every selected slot, or **Cancel Batch** to stop.

In the modern interface, click a slot's action instead of its time. **Batch select** and **Select period** are at the bottom of the menu. While batching, click anywhere in a row to add or remove that slot, or shift-click to add every slot from the last one you picked. Selected slots are ticked, or in the table on a phone have a white ring round the action's icon. Then choose the action for every selected slot from the bar at the bottom of the page. **Automatic** is offered when any selected slot has a manual override, and returns those slots to Predbat's own plan. **Cancel**, or the Escape key, stops without changing anything. Slots 48 hours or more after the start of the current slot can't be selected, as Predbat doesn't accept overrides that far ahead.

Further details of the columns, what they show, the colour coding, etc can be found in the [Predbat plan card documentation](predbat-plan-card.md#understanding-the-predbat-plan).

Where your car paid a different import rate from the house in a slot, the modern interface shows the car's rate, with a car icon, under the house rate in the Import column. It does so in the 'Yesterday + today' view of 'History' and in the plans on the [Compare view](#compare-view). An older day picked from the day buttons shows only the house rate, as Predbat doesn't rebuild that day's car charging slots. The rates can differ on Intelligent Octopus Go once the day's cheap car charging allowance is used up.

In the modern interface, a small **D** beside an import rate means it is lower because of a smart-charge dispatch, such as Intelligent Octopus. A planned dispatch can still move or be withdrawn. A snail beside an export means Predbat will export at less than full power.

In the modern interface, hover over a slot's PV, load, SOC, cost or total to see what it would be in the plan's [pessimistic and optimistic scenarios](customisation.md#expected-pessimistic-and-optimistic-scenarios). On a touch screen, tap the value instead; the load values can't be shown there, as a tap on the load opens its override. A value that is the same in every scenario shows nothing. Only the current plan has scenarios, so the 'History' and 'Compare' views don't show them.

In the modern interface, click a slot's target to set a **Target SOC** (the least the battery should hold) or a **Maximum SOC** (the most it should hold) for that slot. A maximum is shown beside the target as, for example, **max 80%**, and **Remove maximum** clears it. They are the same overrides as the [manual SoC selectors](customisation.md#manual-control).

You can also [create a Predbat Plan card](predbat-plan-card.md) to show Predbat's plan on your own custom dashboard.

### Charts View

The Charts view provides an easy way of viewing a number of pre-created Predbat charts:

- **Battery** - Shows the historic Battery SoC for today and the predicted SoC for the plan duration under the Base/Base10/Best and Best10 scenarios (see [explanation of these terms](what-does-predbat-do.md#basic-terminology).
The chart also shows where charging is planned under the Base and Best scenarios and forced Export under the Best scenario.
If you have more than one inverter, the chart also has an **Actual Inverter N** line for each battery, which is hidden until you click its name in the legend. In the modern interface, tick the inverters you want under **Show each inverter** below the chart.
Each line shows that battery's SoC so far today as a percentage of its own capacity, on a separate 0-100% axis on the right, so one battery can be at 100% while the total is still short of full.
There is no predicted SoC per battery, as Predbat plans all your batteries as one
- **Power** - Shows actual power so far today and the Best plan's forecast power for the plan duration. The forecast lines cover battery charge and discharge, solar generation (PV), house load, car charging load, and grid import/export.
The actual lines (battery, PV, grid and load, from midnight to now) come from the history of `predbat.battery_power`, `predbat.pv_power`, `predbat.grid_power` and `predbat.load_power`, and share the colour of the forecast line they lead into.
Battery is positive when discharging and grid is positive when importing, on both the actual and the forecast lines.
In the modern interface the time before now is shaded, and the peaks above the chart are for the forecast only.
If the plan expects to lose solar to your inverter or export limit, a **pv forecast after clipping** line (**Solar after clipping** in the modern interface) is added, showing the solar that is left. The gap between it and the **pv forecast** line is the clipped solar.
The two are the same while the battery can take the solar above the limit, and the line is left out if nothing is clipped (see [Systems that clip](customisation.md#systems-that-clip))
An actual line only appears if Home Assistant's recorder keeps that sensor's history: if you use a `recorder:` filter that excludes the `predbat` domain, include all four sensors again as shown in the [recorder example in the FAQ](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log)
- **Cost** - Shows the historic import, export and net total cost incurred for today and the predicted cost for the plan duration under the Base/Base10/Best and Best10 scenarios
- **Rates** - Shows historic and future import and export rates along with historic hourly and today currency minor unit (pence, cents, etc) per kWh so you can see where you have earned or spent the most on electricity during today.
  Where a rate source forecasts a low/high range around its prices ([AgilePredict](energy-rates.md#agilepredict-forecast), or `low` / `high` keys on a [spot rate sensor](energy-rates.md#forecast-range-optional)), the range is shaded behind the rate. In the modern interface, point at the chart to see the low and high. It is for information only: the plan uses the rate itself
- **InDay** - Shows Predbat's predicted house load for today, the actual house load that has occurred so far today, and then Predbat's adjusted house load prediction based on the variance of today's actual load to predicted load
- **PV** - Shows today's predicted solar power generation under the PV, PV10 and PV90 scenarios alongside today's actual solar power generation.
  In the modern interface this is the **Solar** chart. Its **1d** range shows today since midnight and the next 24 hours, and **3d** and **7d** cover more days
- **PV7** - Similar to the PV chart, but shows actual solar power generation and forecast for the last 7 days including today
- **PVCalibration** - Shows how PV calibration is working: whether it is on, the day factor applied (and before it was limited by the evidence), the settings in use and when the history was last scanned, then a chart of every stored day's actual / forecast ratio for each half hour against the calibration, the same for whole days, and a short table in two-hour bands. It replaces the PVAccuracy chart; old PVAccuracy links open it
- **Load ML** - Shows the correlation between your actual house load and the [Load ML predictions](load-ml.md), charting current prediction, the 1 hour in the future prediction, and the 8 hours future prediction
- **LoadMLPower** - Similar to the Load ML chart, but also plots actual PV production, predicted PV production and temperature predictions.
- **MarginalCosts** - Shows the marginal cost of consuming extra electricity at different load levels (1, 2, 4, 8 kWh) across upcoming time windows.
  The page contains three sections:
    - A status table showing whether the current marginal rate for each load level is **cheap** or **moderate** based on today's import rate range
    - A compact **Grid Rates** heatmap showing the actual import and export rate at each time window
    - A full **Marginal Energy Cost** heatmap matrix coloured green (cheap) to red (expensive) on a shared scale
- **Curves** - Shows the battery rate grids the plan uses (the rate the battery reaches at each SoC and temperature). The page contains:
    - A status table for the charge and discharge grids: whether a learned grid is in use, where the grid in use came from, how much evidence it has, its temperature range, when it was learned and when the history was last scanned
    - Each grid drawn in 3D (SoC, battery temperature and the rate as a fraction of the rated rate), with the evidence from the last 90 days as dots; drag to turn it
    - A short table of each grid at every 10% SoC and 5 degrees
    See [Checking the grids](apps-yaml-advanced.md#checking-the-grids)
- **Savings** - Shows, as bars for each of the last 28 days, the daily Predbat saving (`predbat.savings_yesterday_predbat`), the daily PV/Battery saving (`predbat.savings_yesterday_pvbat`) and the daily actual cost (`predbat.cost_yesterday`), with the running Predbat and PV/Battery saving totals drawn as lines against a second axis on the right.
The **Daily Actual Cost** bar is what your electricity actually cost that day: the import cost less export income, including the standing charge.
It is `predbat.cost_today` as it stood at 23:59, which Predbat publishes as `predbat.cost_yesterday` from midnight; the chart puts it back on the day it covers, so today has no bar until tomorrow.
A negative bar is a day on which you earned more from export than you spent on import
- **BatteryDegradation** - Shows, for each inverter, the battery's nominal capacity, the usable capacity Predbat has calculated from your charging history (`sensor.predbat_soc_max_calculated`) and the difference as a degradation percentage, over the last 28 days.
Below the chart it says whether [battery_scaling_auto](apps-yaml-advanced.md#battery-size-scaling) is enabled, which is what makes Predbat plan with the calculated capacity
- **PredHeat**, **PredHeatCost** and **PredHeatCalibration** - Shown only when [Predheat](predheat.md) is configured and **switch.predbat_predheat_enable** is on. These are the charts in the [Predheat chart template](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/example_chart_predheat.yaml_template):
    - **PredHeat** - actual and predicted internal, external, target and volume temperatures, the predicted heat-to temperature, and actual and predicted heating energy on a second kWh axis
    - **PredHeatCost** - the heating cost so far today against Predheat's predicted cost, in the same units as your energy rates
    - **PredHeatCalibration** - how well Predheat predicts: its internal temperature predictions 1, 2 and 8 hours ahead and its energy predictions 1 and 8 hours ahead, each drawn at the time it forecast, against the actual values since midnight yesterday. See [Predheat](predheat.md#charts)

Example PV chart:

![image](images/web-interface-pv-chart.png)

### Entities View

This view enables you to look at the history of any Predbat output entity or (input) configuration setting.

Select the entity required to be viewed, the attributes to be charted (defaults to entity state) and the time period of history to view the entity over (but note you may need to [increase HA's purge_keep_days](apps-yaml.md#days_previous) first).

You can select multiple entities and their attributes and Predbat will then display the current entity values, a chart of the selected attribute history, and then a list of prior historical values.
The example below shows Predbat import and export rates charted for the last 7 days:

![image](images/web-interface-entities-view.png)
![image](images/web-interface-entities-chart.png)

In the modern interface, open an entity in the list and choose **History and controls** to see its current state, a chart and a table of past values. Choose from 1 to 90 days of history at the top of the page.

- Numbers are drawn as a line. Text and on/off states are drawn as coloured bars, and hovering over one shows when the state started and ended and how long it lasted. Zoom in with the **+** button, by pinching, or by holding Ctrl while you scroll, and double-click or select **Reset** to go back.
- The table has a row for each half hour. A value that changed during the half hour is marked, with a second colour for one that changed and changed back. Open a row to see its 5-minute slots. Rows where nothing changed are hidden and counted.

Choose **Add entity** to show more entities on the same page. Those with the same unit share a chart, and the table has a column for each. Open **Attributes** under an entity to show its attributes as well as, or instead of, its state. While more than one entity is shown, each has a button to remove it. The page address keeps your choice, so you can bookmark it.

**Download CSV** saves the table's half-hour rows, without the hidden ones.

You can also change a switch, number or select there. The control only appears for Predbat's own settings and the entities of its active components, because Predbat ignores changes to anything else. The classic page also shows a control for other entities, but changing one there has no effect.

If a chart starts later than the range you chose, Home Assistant has no older history for that entity.

### Compare View

The Compare View provides access to Predbat's [Compare Energy Tariff feature](compare.md), which lets you compare what Predbat predicts it would cost you (or you'd gain from export) on different energy tariffs with your predicted load and solar generation.

![image](images/web-interface-compare-view.png)

The view gives four sets of data:

- a table of compared tariffs, when the comparison was last run, the true cost (which includes valuing stored battery charge at the end of the plan), forecast cost, 10% case cost, 7 day average cost, import and export kWh, final SoC, etc.  The 'Compare now' button enables you to start running a full comparison
- a chart showing each of the compared tariffs' true cost over up to 28 days of history, along with the actual cost per day
- a 7 day rolling average comparing each tariff
- each of the Predbat plans produced by the last Compare run.

### WhatIf View

The WhatIf view runs Predbat's [What If annual prediction](annual-prediction.md#using-the-whatif-tab), which estimates a year of electricity costs with and without solar, a battery and Predbat's planning, so you can see what each would save.
It does not change anything in your running Predbat. If you have set a [web login](apps-yaml.md#web-interface), WhatIf asks for it. See [the What If annual prediction page](annual-prediction.md) for how to fill in the form and read the results.

In the modern interface, **Configure**, **Results** and **Compare** are three tabs of one page, so what you have typed into the form is still there after you look at a result.

### Chat View

The Chat tab gives you a conversational way to ask about your Predbat setup, backed by a large
language model. That model can be a hosted one reached through
[OpenRouter](https://openrouter.ai), or one running on your own machine through
[Ollama](https://ollama.com) or anything else with an OpenAI-compatible API. Until a provider is
configured the tab is still there, showing a banner offering to open **Settings** rather than
vanishing without explanation.

A banner across the top of the page is a standing reminder that tool results - including log
lines and configuration - are sent to whichever provider you have configured, and on to whoever
serves the model you choose; dismissing it persists in that browser (via `localStorage`) until its
site data is cleared, not just for the current session. Read the
[chat component's security note](components-ai.md#security-note-chat) before enabling the feature -
in particular, unless you set `web_username` and `web_password` (see
[Web interface in apps.yaml](apps-yaml.md#web-interface)) the web interface has no login, so
anyone who can reach it can use the chat and read every saved conversation.

#### Finding your way around

In the modern interface your chats are listed down the left, with the **New chat** button above them and buttons to rename and delete each one.
On a phone, press **Chats** to show the list. **Settings** is at the top right.
You can type your next message while a reply is being written, and send it once the reply is finished. The rest of this section describes the classic page; everything below it applies to both.

Across the top of the page are a **Settings** button, a **New chat** button, and the title of the
conversation you are reading. Click the title to drop down the list of your saved conversations,
newest first, each showing when it was last updated and its running cost; click one to switch to
it, or the &#10005; beside it to delete it. The pencil next to the title renames the conversation
you are in. Deleting hides a conversation immediately, but its stored copy is not removed - it
remains on disk until it ages out after the chat component's `expiry_days` of inactivity, the same as any
conversation you have not touched.

Only one reply runs at a time across the whole installation - not just per conversation - so the
composer locks itself while a reply is in progress, whichever conversation it belongs to, and a
banner names the conversation that is busy.

If the model wants to change a setting or override the plan, and
`switch.predbat_chat_confirm_writes` is on (the default), it does not run immediately: a
confirmation card appears in the transcript showing the tool name and the exact arguments it wants
to call it with, and the turn waits for you to **Approve** or **Reject** it. Turn the switch off
if you would rather the agent act without asking first.

#### Settings

**Settings** is where you tell Predbat which AI providers to use. Each one has a name of your
choosing, a type (`openrouter`, `ollama`, `openai` or `local`), the URL of its endpoint, an API
key where the provider needs one, and a default model. Choosing a type fills in the endpoint and a
sensible default model for you, so adding a local Ollama is usually just picking `ollama` and
saving.

Pointing this at Ollama on another machine needs two things doing first - Ollama has to be told to
listen on the network, and the URL has to name that machine rather than `localhost`. See
[Reaching Ollama from Predbat](apps-yaml.md#reaching-ollama-from-predbat).

**Fetch models** asks that endpoint what it serves and turns the model box into a searchable list,
which works before the provider has been saved - so you can pick a real model while setting it up
rather than saving blind and finding out afterwards. Only tool-capable models are offered: a model
that cannot call tools cannot drive the agent at all, and would answer from its own guesswork
rather than from your plan. If the endpoint cannot be reached the box stays free text and tells
you why.

**Save to apps.yaml** writes the
lot into the `chat:` block of your `apps.yaml` and closes the dialog, putting you back on your
conversation. Predbat watches that file, so a few seconds later it restarts to pick the change up.
The Chat tab goes quiet for a moment and then reconnects on its own, and any reply that was in
progress is cut short; a note above the transcript says so, and your conversations are saved and
will still be there. Save stays greyed out until you actually change something, so
closing a dialog you only looked at cannot restart Predbat for nothing.

Switching between providers you have already set up is not done here - it is the dropdown next to
the model box, described below. That writes nothing and restarts nothing.

Your API keys are never sent to this page - a provider shows only whether a key is set, and
leaving the key box empty when you edit one keeps the key already in the file, so changing a URL
cannot wipe your credentials. See [AI Chat Agent](apps-yaml.md#ai-chat-agent) for the file format
if you would rather edit it by hand.

Below the providers is a **System context** box. Describe your installation there - the solar
array, battery, inverter, car charger and any sensor names worth knowing - and the model can use
that description to interpret your setup instead of guessing from entity names alone. It is sent
to the provider on every turn of a conversation that has it switched on, so do not put API keys or
passwords in it. **Save to apps.yaml** writes it alongside the providers and restarts Predbat as
usual. The **System context** checkbox in the footer decides whether the conversation you are
reading includes it: new chats default to on, the choice is remembered per conversation, and
changing it takes effect from your next message rather than restarting anything. See
[System context](apps-yaml.md#system-context) for an example and what works well in the text.

Below that are the agent's three permission toggles - **Confirm writes**, **Web search**
and **HA state access**. They are the same switches as `switch.predbat_chat_confirm_writes`,
`switch.predbat_chat_web_search` and `switch.predbat_ai_ha_state_enable` under
[Config](#config-view), not a per-tab copy of them: a change here takes effect everywhere, which
for HA state access includes the MCP server, and applies the moment you make it rather than
waiting for the Save button. See the
[chat component's switch table](components-ai.md#ai-chat-agent-chat) for what each one allows.

#### Choosing a provider and a model

A dropdown at the bottom left names the provider that is answering - and so also names the
endpoint the model list beside it came from. With more than one provider configured you can
change it there, and it takes effect at once: nothing is written to `apps.yaml` and Predbat does
not restart, because every provider is already in the file and which one answers is only a
preference. Your choice is remembered across restarts. The model list is refetched when you
switch, since the models on offer belong to the endpoint rather than to Predbat.

In the modern interface, press the button showing the model's name to search the models. In the classic interface, a model search box beside it lets you choose a different model for that one
conversation. Each result shows its price and context window - the price is US dollars per
million tokens, input then output, so `$2/$10  1000k` means $2 per million tokens in, $10 per
million out, with a one-million-token context. Models that cost nothing show `free`, and
OpenRouter's routing models (`openrouter/auto` and similar) show `varies`, because what they cost
depends on which model they route your request to. Click it and type to filter - OpenRouter offers
several hundred tool-capable models, so it filters on both id and name rather than being a plain
dropdown. Your choice is remembered per provider as the starting point for new conversations and
survives a restart, so setting a provider's `model` in `apps.yaml` is optional; if you do set it,
it is what new conversations use until you pick something else.

Everything about the model is per provider, including a choice made inside one conversation. A
model id only means anything to the endpoint serving it, so switching provider does not carry your
OpenRouter model over to Ollama - it goes back to whatever you last chose on that provider, or to
its default. If neither is available, the box says **Pick a model to start** rather than naming
something the endpoint would reject. Switching back restores what you had. If the provider's catalogue cannot
be fetched, only the configured model is offered.

Beside it, Predbat shows the token usage and cost of the turn that just completed, the
conversation's context size against the selected model's limit, and the running total cost for
the whole conversation - the costs come from the provider's own reported pricing for the model in
use, where it publishes any.

### Log View

Predbat writes detailed logging, status and progress activity information to a logfile as it runs and so the Log view provides an easy way to see and download the Predbat logfile.

![image](images/web-interface-log-view.png)

In the classic interface, the Log view opens in the Warnings tab which shows a filtered list of Warnings and Errors in the Predbat logfile.

The Errors tab shows a filtered list of logfile Errors, the Info tab shows a filtered list of Info and Error logfile entries, and the All tab shows all entries in the Predbat logfile.

In the modern interface, select **Info**, **Warnings** and **Errors** in any combination to show only those levels. The page opens with **Warnings** and **Errors** selected. Select **All** to show every entry, including those with no level.

Select **Exclude** to hide entries containing certain text, such as a message that repeats often. Enter one phrase per line. The button then shows how many phrases are hiding entries. **Clear** removes them all. Phrases are saved in this browser only, and downloaded logs still contain every entry.

Normal and info log messages are coloured Green, Warnings are Orange, and Errors in Red.  The Logfile view shows newest entries at the top and auto-refreshes so as Predbat is executing the most recent logs will appear at the top and the log will scroll downwards.

In the classic interface, use the Download tab to save the log file.

In the modern interface, open **Log** to download files for a [bug report](customisation.md#sending-debug-information-with-a-bug-report). All three downloads work with debug mode off.

- **Download log** saves `predbat.log`.
- **Download debug YAML** generates a snapshot of the current state and saves it as `predbat_debug.yaml.txt`.
- **Download debug history** saves recent snapshots as `predbat_debug_history.tgz.dmp`.

On a phone held sideways, the buttons stay on one row to leave more room for the log. Swipe the row sideways to reach the ones that do not fit.

Further details about the Predbat logfile and its location is [described in the output data document](output-data.md#predbat-logfile).

### Plugins Menu

The Plugins menu only appears when you have installed a [plugin](plugins.md) that adds its own pages; each page it registers is listed there, so most people will not see this menu.

### Settings Menu

The **Settings** menu groups the views for configuring Predbat. Click it to open the list. If `apps.yaml` has an error, a warning sign shows on **Settings** as well as on **Apps**.

#### Apps View

The Apps view allows you to look at your `apps.yaml` configuration and to modify the values within the web browser without having to edit the YAML file directly.
Click the edit button to change a value, when all the edits are complete hit save to save the `apps.yaml` and Predbat will automatically be restarted with the new configuration.
Each save first copies the current file to `apps.yaml.backup`.

<img alt="image of Predbat apps view" src="https://github.com/user-attachments/assets/f9aacd17-f25b-45d6-95fe-229431a1f4d6" />

Alongside the edit button, each entry of a list and each setting within it can be removed with the **Delete** button, and new ones created with the
**Add item** and **Add setting** buttons at the end of each group. This is how you add, change or remove a [tariff to compare](compare.md) without hand-editing
the YAML - **Add item** against `compare_list` asks for the new tariff as one `setting: value` per line, starting from a template of the required `name` and `id`.
Deletions and additions are only pending until you hit save, so they can be undone first with the **Undo**, **Remove** and **Discard Changes** buttons (**Discard** in the modern interface).

A value that is a Home Assistant entity links to its [Entities view](#entities-view), and still does after you edit it. If you follow a link, or the page refreshes itself, while you have unsaved changes, your browser asks before leaving the page.
Choosing another page in Home Assistant's own sidebar gives no warning, so save first.

Predbat validates your `apps.yaml` every time it runs and if there are any configuration issues it displays a count of those errors and highlights the items in error in red:

![image](images/web-interface-apps-yaml-validation-error.png)

Further details of the `apps.yaml` error can be found in the [Predbat Log](#log-view).

If a setting refers to a password or API key by its name, such as `{octopus_api_key}`, both interfaces show `xxx` in its place.

In the modern interface the settings are grouped as they are on the [Config View](#config-view), with your [tariffs to compare](compare.md) in a section of their own.
The filter finds a setting by its name, description or value. Each value that names a Home Assistant entity shows its current state, and editing one offers your entities as you type.
Passwords and API keys show as **Hidden** until you press **Edit**. You can also change a setting listed as an error, such as a wrong sensor name; one that needs a list or group instead of a single value has to be corrected in the [editor](#editor-view). Any settings Predbat does not recognise are listed at the end, which helps to spot a misspelt name.

#### Config View

The Config view provides a way to see and change all of Predbat's configuration entities in Home Assistant.  For each entity is displayed the name, entity type, the current entity value and Predbat's default value for that entity.

Any entities that are coloured pale red simply denote entities where you have changed the value from Predbat's default value - it does not indicate that the entity value is in error, its just that its different from the default value.

Any entity name can be clicked to swap to the [Entities view](#entities-view) for that entity. In the modern interface, click the entity ID under the setting's name.

![image](images/web-interface-config-view.png)

You can also create a [custom dashboard to see and update Predbat's control entities](output-data.md#creating-a-compact-predbat-control-dashboard);
and full explanation of Predbat's control entities and what they do can be found in the [customisation documentation](customisation.md).

#### Components View

The Components View enables you see the current status of the different [Predbat Components](components.md) and the key configuration settings being used by those components.

You can restart individual Predbat components if required.

You can also edit a component's `apps.yaml` settings. Each setting has an input for its type: a toggle for on/off settings, a dropdown for settings with a fixed set of choices, one box per entry for lists, and a check that numbers are valid. Predbat restarts when you save. The Edit button is greyed out for a component with no settings.

Choose a component's **Entities** count to list the entities it provides, with their current states. You can search the list, and each entity links to its history and controls.

Each save first copies the current `apps.yaml` to `apps.yaml.backup`.

#### Editor View

The editor view allows you to edit `apps.yaml` as text directly within the web interface. If you make a syntax error then the error will be highlighted and save will be disabled pending a fix.

<img alt="image of Predbat Editor view" src="https://github.com/user-attachments/assets/17383694-2300-4c81-996e-63970671b903" />

Each save first copies the current file to `apps.yaml.backup`. In the modern interface the editor keeps your undo history and anything you type while it saves, and warns you before you leave the page with unsaved changes. Choosing another page in Home Assistant's own sidebar gives no warning, so save first.
If `apps.yaml` was changed elsewhere since you opened it, the modern editor doesn't overwrite it: copy your edits, choose **Revert** to load the new version, then make them again.

### Advanced Menu

The **Advanced** menu groups the views most users rarely need. Click it to open the list.

#### Discovery

The Discovery view shows the catalogue of inverters, meters and other devices Predbat has discovered. Identifying values are redacted by default; **Show raw values** shows them in full. **Not reported yet** means Predbat has had no report from that component.

#### Browse View

The Browse view gives a simple file system browser to enable you to view any of the configuration, output and code files in the directory that Predbat is installed in. In the modern interface the folder list starts closed on a phone; the button beside the path opens it.

You can navigate around subfolders and view files, but not make any changes using the Browse view.

Previews are limited to 1 MB. A larger file, such as a long `predbat.log` or a debug dump, or a binary file shows a notice with a download link instead.

#### Internals View

The Internals view gives a view of Predbat's internal operations.

It gives the hierarchy of threads, and their status; and the Predbat code object hierarchy.

These are intended for debugging and developer activities, in normal use you can ignore this view!

#### Kraken API Key

The Kraken API key generator creates an API key for an E.ON Next or EDF account, for use with the [Kraken component](components-energy.md#kraken-energy-kraken). E.ON Next customers currently need one, because E.ON Next no longer accepts email/password sign-in for the Kraken API and its website does not offer a key.

In the modern interface, open **System → Kraken API Key**.

1. Sign in to your E.ON Next (or EDF) online account in a desktop browser, open the developer tools (**F12**) and choose the **Network** tab.
2. Refresh the page, filter on `graphql`, click one of the requests and copy the value of the **Authorization** request header.
3. Paste it into the page, choose your supplier and click **Check account**.
4. If the account has no key, click **Generate key**. If it already has one, the page shows it masked: Kraken never shows an existing key in full, so you can only get one by generating a new key, which **replaces** the old one. Anything else using the old key stops working until you give it the new one, so the page asks you to confirm first.
5. Copy the key into `secrets.yaml` and set `kraken_auth_method: api_key` and `kraken_key: !secret kraken_key` in `apps.yaml`.

The key is shown once. Predbat sends the token only to your supplier's Kraken API and does not store or log the token or the key.

### Docs View

Provides a quick link to the [Predbat documentation](https://springfall2008.github.io/batpred/).

### Toggle Dark Mode

As it says, toggles the Predbat web interface between light and dark mode.

![image](images/web-interface-dark-mode-power-chart.png)

## Use the modern interface

Predbat has two web interfaces. The modern interface is the default, and opens at `./ui/`.

**The classic interface will be removed in a future release.** Every classic page shows a notice saying so, with a link to the modern interface. If the modern interface is missing something you need, please raise a [Predbat GitHub issue](https://github.com/springfall2008/batpred/issues).

The modern interface includes the Overview, Dashboard, Plan, Charts, Solar Forecast, Compare, configuration and system pages in one responsive interface. Until the classic interface is removed, **Classic interface** in the menu opens it, and **New interface** in the classic menu takes you back.

Your browser remembers the interface you choose for this Predbat installation. Opening the main address uses that preference. If you haven't chosen one, or browser storage is unavailable, it opens the modern interface. No configuration change or restart is needed. Links to individual classic pages, such as `/plan`, still open the classic page for now; change saved ones to the modern address, such as `/ui/plan`.

Open **Theme & UI** from the modern interface's menu to change how it looks. **Appearance** chooses light, dark or automatic mode (following your device), puts the menu along the top or down the side, and offers a larger text size. **Plan** starts with [**Show debug**](#restart-predbat-and-use-the-debug-panel), and chooses whether the Detailed Plan fills whole cells with colour (**Cells**, the default), including the action: strong for charge and export, paler for hold and freeze, and none for demand, marks each value with a coloured dot (**Dots**), or underlines it in its colour (**Underline**), and, under **Layout on phones and tablets**, how it fits screens up to 1024 px wide: **Fit to width** (the default) shrinks the whole table to fit the screen; on a touch screen you can then press anywhere in an action, rate, load or target cell to change it, or pinch with two fingers to enlarge the table and back again, including in the Home Assistant app, and your browser remembers the size, and **Scroll** keeps the table at full size and scrolls sideways. **View** is **Table** by default; **Cards** puts each slot in its own box with larger text. Its values still line up from one slot to the next, but fewer slots fit on the screen. On screens up to 1024 px wide each card names its own values, over as many lines as they need: on phones Import is above Export, PV above Load, SOC above Target and Cost above Total, with any other values in slim lines below. Prices and costs have their unit beside the name, such as **Import p**. The action's colour fills the left side of these cards, whichever **Plan colours** you choose. The day stays in view as you scroll. **Layout on phones and tablets** only applies to the table, so it is hidden while you use cards. **Row height** is **Comfortable** by default; **Compact** makes the rows shorter on every screen size, so more of the day fits. **Visible sections** shows or hides the **Plan Summary** and **Plan Timeline** above the Detailed Plan, for example to go straight to the plan on a phone (the **Detailed Plan** button at the top goes when both are hidden); the Dashboard keeps its Plan Summary. **Visible columns** chooses which columns the Detailed Plan shows, including on the Compare view. Time, Action, Import, Load, Target, SOC and Total always show. Export, PV, Car, iBoost, Cost, CO₂ intensity and CO₂ total are ticked by default, although Car, iBoost and the CO₂ columns only appear when Predbat is set up for them. Phones start with PV, Car, iBoost and the CO₂ columns unticked, to keep the text large, although their cards show PV. For the same reason, **Fit to width** leaves out, on screens up to 700 px wide, the Plan debug columns (Clip and XLoad) and, on the History view, Diff and the debug snapshot links. **Battery kW** and **Grid kW**, off by default, add the average power in each slot: battery is positive when discharging and negative when charging, and grid is positive when importing and negative when exporting. The 'Yesterday + today' view and older days have no figures for them; 'Yesterday without Predbat' shows its simulated ones. To leave room for bigger text, phones show the table's numbers without their units and list the unit of each column shown under the table. The cog at the top right of the Detailed Plan opens the same **Plan** options over the plan, so you can see each change without leaving the page. The History views and the **Compare** and **What If** plans have the cog too, without **Show debug**, which only changes the live plan. The camera beside the cog makes an image of the table, including the parts outside the screen, with the columns, colours and other options you have chosen; this can take a few seconds. It holds the first 24 hours of the plan; **Hours to include** changes that to 12 or 48. The Plan total row is for the whole plan, so it is left out of an image that stops before the end. **Save image** downloads it as a PNG file, named with the plan's date and, on Compare, the tariff, and on a phone or tablet you can also press and hold the image to save or share it. **Copy image** puts it on the clipboard; browsers only allow this over HTTPS, so the button is missing when you open Predbat at a plain `http://` address. The **Icon key** below the table explains the symbols and colours. On screens wider than 1024 px, **Table width on desktop** makes the table only as wide as its contents (**Fit content**, the default) or stretches it across the page (**Fit page**). Each slot shows its weekday beside its time; on phones the slots show only the time, and the first column's heading shows the day in view instead. Cards on screens up to 1024 px wide show only the time too, under a heading for each day. If you chose **Dots** before the default changed, choose it again after updating. These choices apply straight away and are saved in this browser only. The page also holds the theme colours, the battery SOC levels and the [Overview settings](#overview-settings). Theme colours and battery levels preview until you press **Save** in the bar at the top, which stays in view as you scroll.

On the modern interface's **Theme & UI** page, choose a **Default page** under **Interface preferences**. Select **Last opened page** to return to the most recent page in this browser, or select Dashboard, Plan, Overview or Charts to always start there. If you chose another page in an earlier version, it stays selected until you change it. **Last opened page** skips **Theme & UI**, **Chat** and plugin pages. The new choice takes effect the next time you open the interface, not on the current page. The preference is saved automatically in your browser, so different browsers or devices can use different pages. It survives Predbat upgrades, but clearing browser storage resets it to Dashboard. A direct page link always opens the linked page.

### Keyboard, screen reader and high-contrast use

- On a phone or narrow window, the menu keeps the keyboard inside it while it is open. Press Escape, or choose the close button, to return to the button that opened it.
- On the Plan page, **Detailed Plan** at the top goes straight to the table, past the summary and chart.
- On the Plan page, Tab moves through the choices in a slot's action, rate, load or target box. Escape closes the box and returns to the button that opened it.
- The browser tab names the page that is open, such as **Plan | Predbat**.
- Switches and selected buttons follow your system's colours when a high-contrast mode is on, such as Contrast themes in Windows.

### See further ahead on the marginal costs chart

The modern interface's marginal costs chart shows at least the next 12 hours. If you set [marginal_forecast_hours](apps-yaml.md#marginal_forecast_hours) higher in `apps.yaml`, the chart extends to the last time window in the forecast. The **24h**, **3d** and **7d** buttons change how much history it shows.

Below the chart is a table of the forecast windows, which shows at a glance when extra energy will be cheapest. It has the marginal cost of using an extra 1, 2, 4 and 8 kWh in the hour from each time, and the grid import and export rates then. Every cell is coloured on one scale, from green (lowest) to red (highest).

### See all the performance and health metrics

**Performance and health** on the Dashboard starts with the first row of system health cards, plus any other system health card that has a problem. Select **All metrics** to show the rest, including the charts, costs and savings, API services, and control conflicts and failures. Control conflicts and control failures also show without it while there are any from the last 24 hours.

### Restart Predbat and use the Debug panel

To restart Predbat, open the **System** menu and select **Restart Predbat**. Predbat asks you to confirm before it restarts.

The **Debug** panel is always shown at the foot of the Dashboard. It has a **Restart Predbat** button. Select **Debug files** to show the downloads for `apps.yaml`, `predbat_debug.yaml`, `predbat.log`, the plan and the debug history. None of these need debug mode.

The `apps.yaml` **Live** and **File** buttons ask whether to download the file **Masked** (credentials redacted, the one to attach to a bug report) or **With credentials**. **Cancel** downloads nothing.

The panel has no debug switch: `switch.predbat_debug_enable` is a developer tool and isn't needed for any of these (see [Developer debug mode](customisation.md#developer-debug-mode)).

To see the figures behind Predbat's decisions on the Plan page, select the cog at the top right of the Detailed Plan and turn on **Show debug**. It is also in the **Plan** section of **Theme & UI**. It adds the import and export rates after losses, the 10% PV and load forecasts, and the Clip and XLoad columns to the live plan. It is off by default, saved in this browser only, and doesn't need expert mode. The figures also show, whatever you choose here, while **HTML Plan Debug** (`switch.predbat_plan_debug`, an expert mode setting) is on (see [Predbat Plan debug mode](predbat-plan-card.md#debug-mode-for-predbat-plan)).

The **Status Notify** switch on the Dashboard status card is `switch.predbat_set_status_notify`. It turns on and off the notifications Predbat sends when it changes state, such as Charging or Exporting.

### Check that Predbat is running normally

The status card at the top of the modern Dashboard shows Predbat's current state and its detail, such as the target SoC. Hover over them for any extra information Predbat recorded with the status.

- **(unhealthy)** after the status means Predbat isn't running normally, for example because a component has stopped or no run has finished for 15 minutes. Check **Components** and the **Log** for the cause. After a restart it isn't shown until the first run finishes, or for 15 minutes.
- **Config** shows how many errors Predbat found in `apps.yaml`. Select it to open **Apps**, which lists them. While there are any, a warning triangle linking to **Apps** also shows in the menu on every page, and in the bar at the top of the screen on phones.

### Compare tariffs in the modern interface

The **Compare** page's **Last compared** column shows when each tariff's results were calculated. If an entry in `compare_list` can't be used, for example because it has no `id` or repeats another tariff's, the page lists it under **Skipped tariffs** with the reason.
Fix the entry in `apps.yaml` and run the comparison again. See [Comparing Energy Tariffs](compare.md) for how to set up your tariffs.

### Read the solar forecast

The **Solar Forecast** card on the Dashboard shows today and the next three days. The figures are the ones Predbat plans with: calibrated while `switch.predbat_metric_pv_calibration_enable` is on, otherwise your provider's own forecast.

- **Generated today** is the energy your panels have produced so far, with today's whole forecast below it. The line under that says how far you are above or below what the forecast expected by now. Without a **pv_today** sensor in `apps.yaml`, the box shows only today's forecast.
- **Low** and **High** on the following days are the 10% and 90% forecasts. Generation is expected to fall between them on most days.

The card is hidden if Predbat has no solar forecast.

Select **View full solar forecast** on the card, the arrow at the top right of the Overview's solar card, or **Solar Forecast** in the **Predbat** menu, to open the **Solar Forecast** page. It repeats the summary, then has a section for every day in the forecast with:

- the day's total and peak power, each as the forecast Predbat uses, the 10% and 90% forecasts, and the forecast before calibration (or the calibrated one, if calibration is off)
- for today, what is expected by now, what is still to come and the power forecast for now. If your provider's forecast starts part-way through the day, or covers only today, the first two are left out, because the forecast for the morning may be missing
- **Power through the day**, the forecast for each slot, with the time of the peak and when the sun starts and ends. Select the heading to open it
- for today, a graph of the average power forecast and generated in each hour with sun. **Now** marks the present hour, and on a phone the graph opens there: swipe it to see the rest of the day. The row under the times gives the average power in each hour: generated in orange, forecast in blue for the hours to come, and both for the present hour. It has **View solar chart** to open the full [Solar chart](#charts-view)
- **Forecast history**, which opens the history of the day's [solar forecast sensor](output-data.md#solar-forecast-data).

To see the weather on this page too, turn on **Detailed weather forecast** in the [Overview settings](#overview-settings). Each day then shows its conditions, high and low temperatures and rain, and each slot the weather for its hour, as far ahead as your weather integration forecasts. Below today's graph, each hour has its conditions and temperature, with the cloud cover and chance of rain if your weather integration supplies them. Hours that have passed show the weather Home Assistant recorded, without a chance of rain. They are blank if your recorder leaves out the weather entity.

### Read the Dashboard Power Flow diagram

**Refresh** asks Predbat to read the inverter now, instead of at its next scheduled read. Use it after changing something on the inverter. The diagram updates by itself once the new readings arrive.

The caption under **Battery** shows whether it is **Charging**, **Discharging** or **Idle**, and a lightning bolt appears on the battery icon while it charges. **Grid** shows ↓ when importing and ↑ when exporting.

**Home** excludes EV charging in both [charger wiring configurations](car-charging.md). With `switch.predbat_car_energy_reported_load` on, the diagram connects **Car** to **Home** and deducts charging power from the measured house load. With the switch off, it connects **Car** to **Grid** and uses the measured house load unchanged.

**Losses**, under the diagram, is the power going in (solar, battery discharge and import) less the power going out. It is mostly inverter and battery conversion losses, but the readings aren't all taken at the same moment, so it can jump about. Hover over it or tap it for a reminder of this. It is hidden when there is nothing left over, or when **load_power**, **grid_power** or **battery_power** isn't set in `apps.yaml`.

If you have a heat pump, turn on **Subtract heat pump** to exclude its power from **Home** as well.

### Configure the Overview page

![Overview page showing live energy cards around the house](images/web-interface-overview-view.webp)

_This screenshot predates the terminology update; the current card title is **Heat pump**._

Overview reads the standard grid, solar, home and battery data from your existing Predbat configuration. You don't need to duplicate those entities. The electric vehicle (EV) and heat-pump cards accept extra, optional entities.

With carbon enabled, the Grid card shows the current carbon intensity and the carbon of today's imports. If no carbon forecast has arrived (for example while the Carbon Intensity API is down), it hides those figures and shows **Carbon data unavailable** in orange under the grid power instead.

For all forecast sources, **Forecast today** on the solar card shows Predbat's published forecast (`sensor.<prefix>_pv_today`). If that forecast is unavailable, the card uses the Home Assistant sensor configured in `pv_forecast_today`.

The solar card can display the current weather, and optional weather effects can be shown on the house view. To enable, add a weather entity:

```yaml
pred_bat:
  # Weather and temperature shown on Overview
  weather: weather.forecast_home
```

Add the EV entries only when Predbat's supported charger integrations haven't configured them automatically. Use one list item per car, in the same order for every setting:

```yaml
pred_bat:
  # Tell Predbat how many cars the lists below describe.
  num_cars: 1

  # Current charger power in W, kW or another convertible power unit.
  car_charging_power:
    - sensor.your_ev_charger_power

  # Charger connection state, such as unplugged, connected or charging.
  car_charging_status:
    - sensor.your_ev_charger_status

  # Current vehicle battery state of charge as a percentage.
  car_charging_soc:
    - sensor.your_ev_battery_percentage

  # Incrementing charger energy (session, daily or lifetime; Wh or kWh).
  car_charging_energy:
    - sensor.your_ev_charger_energy_today
```

The EV card's **Energy today** is the energy charged since midnight, worked out from the `car_charging_energy` history Predbat already loads for planning, so its units and `car_charging_energy_scale` are applied and a session, daily or lifetime sensor all work. A per-session sensor that resets from below 1 kWh outside midnight is read as a small dip rather than a reset, so the start of that new session can be missed. It updates with each 5-minute fetch cycle rather than live, and while a newly added sensor has less than a day of history it shows everything recorded so far.

With more than one car, the EV card lists the available status and state of charge for each car. Charger power and energy are shown as combined values; the house image continues to show one representative car (see [Overview settings](#overview-settings) to hide it while unplugged). When a per-car `car_charging_now` entity is configured, its reading identifies that car as charging. The card does not assign shared charger power to an individual car.

Optional `car_names` can make the entries easier to recognise. Leave an entry empty or omit trailing entries to use `Car 1`, `Car 2`, and so on. The Overview counts from 1 while Predbat's car entities count from 0, so `Car 2` is car 1 (for example `predbat.car_soc_1` and `car_charging_soc(1)`). For example:

```yaml
pred_bat:
  num_cars: 3
  car_names:
    - 'Family car'
    - ''
    - 'Work car'
```

The other car-specific lists must follow the same order as the names. See [multiple electric cars](car-charging.md#multiple-electric-cars) for the planning settings.

To add an air-source or ground-source heat pump to Overview, enable the card explicitly and provide a daily energy entity if one is available. The existing `ashp_*` setting names are retained for compatibility and work with either type of heat pump:

```yaml
pred_bat:
  # Show the heat-pump card without a PredHeat configuration.
  ashp_enable: true

  # Optional current electrical power draw and operating mode.
  ashp_power: sensor.heat_pump_power
  ashp_status: sensor.heat_pump_status

  # Optional indoor temperature in °C.
  internal_temperature: sensor.living_room_temperature

  # Optional daily heat-pump electricity use in kWh.
  heat_energy: sensor.heat_pump_energy_today
```

ashp_status should point to an entity that returns `off` / `hot_water` / `heating` depending on the status. An example helper for this:

```yaml

{% set output = states('sensor.heat_pump_energy_output') | float(0) %}
{% set unit = state_attr('sensor.heat_pump_energy_output', 'unit_of_measurement') %}
{% set watts = output * 1000 if unit == 'kW' else output %}

{% if watts < 100 %}
  off
{% elif is_state('sensor.ch_or_dhw', 'HW') %}
  hot_water
{% else %}
  heating
{% endif %}

```

When PredHeat is configured in `pump` mode, Overview enables the heat-pump card automatically. It reuses PredHeat's daily heating energy and indoor temperature from `predheat.internal_temperature`; no duplicate Overview setting is needed. PredHeat also publishes the calculated indoor temperature as `sensor.predheat_internal_temp` by default. Without PredHeat, set the top-level `internal_temperature` shown above and `ashp_enable: true` to show the heat-pump card.

Overview uses `predheat.weather` when PredHeat is configured. Otherwise it uses the top-level `weather` setting shown above. For compatibility with earlier test releases it will still try `weather.forecast_home` when neither is set. If the selected entity does not exist, Overview hides the weather reading and weather effects.

The modern `apps.yaml` editor validates these settings and suggests entity IDs from Home Assistant. Open **Configuration > Editor**, enter one of the entity settings, then choose the matching entity from the suggestions. Hover over a setting to read its schema description.

### Overview settings

Select the settings button at the bottom right of Overview, which opens the **Overview** section of the **Theme & UI** page, to choose what Overview shows. These switches apply straight away and are saved in this browser only, so a wall tablet can show something different from a desktop. You can also open **Theme & UI** from the menu and scroll down to **Overview**. The same section holds the [custom house images](#customise-the-overview-house), which every browser shares.

- **Weather effects** (on by default): rain, snow, fog and storm effects over the house. Clouds drift over the sky to match the weather entity's `cloud_coverage` attribute (few, some or many clouds), or follow the condition (partly cloudy, cloudy, or windy and cloudy) when the entity has no coverage. The sun and moon (with its current phase) sit above the roof, moving left to right through the day from their real positions, worked out from the `zone.home` location. They are hidden in rain, snow, fog and storms. In wind of 15 km/h or more the rain leans the way the wind blows, using the entity's `wind_speed` and `wind_bearing` attributes. The rain falls faster the more rain is forecast for the current hour (from 1 mm/h up to 4 mm/h), or by the condition (pouring is faster) when the forecast has no amount. Snow and rain shows the snow with slow rain over it. When it's dry and the wind is 15 km/h or more, faint horizontal lines sweep across the scene the way the wind blows, more and faster as it strengthens.
- **Detailed weather forecast** (off by default): turns the solar card into a **Solar & Weather** card. It shows the outdoor temperature beside the solar power, the current conditions with today's high and low, and the weather for the next 12 hours in two-hour steps, with the chance of rain where it is 20% or more. It also adds the weather to the [Solar Forecast page](#read-the-solar-forecast).
- **Daily forecast** (on by default, needs the detailed forecast): adds today and the next three days, with each day's high and low.
- **Only display car when plugged in** (off by default, listed when Predbat has a car): shows the house without the car while every car is unplugged. The EV card and the charger on the wall stay. Predbat uses each car's `car_charging_plugged` sensor, which most of its charger integrations set for you, and otherwise its `car_charging_status` text, such as `unplugged`, `disconnected` or `available`. A car that is charging always counts as plugged in, and the car stays on show when its state isn't known. `car_charging_planned` is not used, as many chargers turn it off when a charge finishes. If you have uploaded an image with the car but not the matching one without it, your image stays.
- **Decorations** (on by default): decorates the house for the season. From 27 to 31 October each year it gets pumpkins (lit at night), headstones, a cobweb, bats and a witch at the window. On 5 November, Bonfire Night, a bonfire burns on the lawn after dark. Fireworks go off behind the house on the nights of 31 October, 5 November and 31 December, until 1am. From 1 to 31 December each year it gets fairy lights, a wreath and a lit tree. On 4 May each year a second, solid red moon hangs over the house all day, and after dark the night sky turns dusky pink and purple (the Retro theme shows the moon but keeps its plain background). A custom house image is never decorated, as its roof and windows may be somewhere else.

For both forecast settings, the forecast comes from Home Assistant's `weather.get_forecasts` action on the weather entity Overview uses. Predbat fetches it at most once every 15 minutes. If the weather integration doesn't provide hourly or daily forecasts, that row is left out.

### Customise the Overview house

You can replace the house artwork on Overview from the modern interface's **Theme & UI** page. Custom images and line positions are saved with Predbat, shared between browsers and retained when Predbat is upgraded.

Predbat stores the original PNG or WebP files and `positions.json` in `<config_root>/customisation/house/` (typically `/config/customisation/house/` on Home Assistant). Include this folder in backups.

The house has 16 variations: day or night, with or without snow, and with a car, a heat pump, both or neither. The editor lists only the four variations Overview can show for your system (day or night, with or without snow, matching whether Predbat has a car or heat pump configured), or eight with **Only display car when plugged in** on, so you can upload images with and without the car, plus any variation you have already uploaded an image for. Choose a variation and upload a PNG or WebP image of up to 10 MB. These formats support transparent backgrounds. You can upload only the variations you want; any variation without a custom image shows the original artwork. Until you upload an image, saved line positions also apply to the original artwork. Once you have uploaded any image, the positions are assumed to fit your images, so variations without a custom image go back to the original line positions.

Images are displayed without stretching or cropping. The original artwork uses a 5:4 aspect ratio (1500 × 1200 pixels), which is recommended but not required. All custom images share one set of line positions, so keep the house, solar panels, battery, car and heat pump in the same relative positions across your variations. Different image shapes or layouts may make this harder to achieve.

In **Custom house images**, choose a variation to preview, then choose a line or point and drag the handles to adjust the information-card connectors and the endpoints and bends of the animated energy-flow lines. Before you upload an image, the preview shows the original house. The initial positions match the original house. Use **Save positions** to apply changes or **Cancel** to discard them, and preview other variations to check that the shared positions line up. Uploading or removing an image takes effect immediately and does not change the shared positions.

You can remove individual custom images to restore their original artwork, reset the custom line positions without removing images, or reset all house customisations. Resetting all customisations asks for confirmation. Removing images keeps the saved line positions, so if you remove every custom image, those positions apply to the original artwork again. Use **Reset positions** if they no longer line up.

### Currency

The modern interface shows money in your configured [currency_symbols](apps-yaml.md#currency_symbols): costs and savings use the main unit (for example `£1.25`), a plan slot's **Cost**, **Billed** and **Diff** use the minor unit (for example `+19p`), and rates use the minor unit per kWh (for example `12.35p/kWh`).

When Predbat knows your currency's ISO code, costs and savings follow your browser's language instead, with the symbol in the right place and the right separators, for example `1 234,56 kr` or `1.234,56 €`. Predbat uses Home Assistant's currency (**Settings > System > General**), or [currency_code](apps-yaml.md#currency_code) in `apps.yaml` when that is set. Predbat reads Home Assistant's currency once, so if you change it there, restart Predbat to pick up the change. The code is only used when its symbol is the main symbol in your `currency_symbols`, so a Home Assistant install still on its default EUR keeps showing `£` if that is what you configured. Money always shows two decimal places, because Predbat works in hundredths of your main unit. Rates keep your minor-unit symbol.

### Changing plan and Config numbers

In the modern interface, clearing a number box never saves 0. If you clear the box when overriding a rate, load forecast or target SoC on the Plan page, Predbat asks for a valid number and the plan stays as it was. Enter `0` if you do want zero.

On the modern Config page a number is saved when you leave its box. If the box is blank, or the number is outside the setting's limits, it isn't saved: the previous value goes back in the box and a message underneath gives the limits. The previous value also comes back if Predbat can't save the change.

### Plan Timeline

The modern Plan page shows a timeline of Predbat's planned actions (charge, export, demand and so on) above the plan table. Select an action to see its details: the target and predicted SoC, the import and export rates, its duration, and the solar generation forecast for that period. To hide the timeline or the summary above it, untick them under **Visible sections** in the plan's settings (the cog at the top right of the Detailed Plan). Every other row of the table is lightly shaded, so a slot is easier to follow across the columns. To see each slot as a separate card instead, choose **Cards** under **View** in the same settings.

If an override can't be saved after you have closed its menu or box, the reason appears at the bottom of the page with the slot's time. Click anywhere to dismiss it.

For an export, freeze export or held export action, the details also show what the export is worth:

- **Exported** - the energy Predbat expects to send to the grid during the action, in kWh
- **Income** - each slot's export multiplied by that slot's export rate, added up
- **Battery cycle cost** - the [battery cycle cost](customisation.md#battery-margins-and-metrics-options) (`input_number.predbat_metric_battery_cycle`) for the battery energy that reaches the grid, counted twice because that energy was charged into the battery and then discharged; shown only when that setting is above 0
- **Net of battery wear** - income less the battery cycle cost. It does not include what the energy cost to charge the battery in the first place, so for a battery charged from the grid it is not your profit on the export

Amounts under 1 in your main currency are shown in the minor unit (for example 88.0p) so small sums keep their precision.

These figures are not shown on the History view, because Predbat has no forecast export to show for a past day.

If your [export_limit](apps-yaml-inverter.md#export_limit) is below the battery's export rate, the explanation for an export action names both, for example "discharging at up to 10.00kW (grid export limited to 3.68kW)". The plan already limits export to `export_limit`, so the predicted SoC and the exported kWh take the limit into account.

### Chart controls

The **PV calibration** tab shows whether [PV calibration](customisation.md#solar-pv-adjustment-options) is on, and if not why; the day factor applied; the settings in use; and when your history was last scanned and will be next. Once there are enough valid days it draws each stored day as a dot, for every half hour and for the whole day, against the factors worked out from them. Larger dots had more forecast energy, fainter dots are older and hollow dots are down days, which are not used. A ratio of 1 means the forecast was right; ratios above 3 are drawn at 3, and pointing at a dot gives the real one. The table below the charts gives the same comparison in two-hour bands.

When [Predheat](predheat.md) is configured and its enable switch is on, the Charts page includes three more tabs. Temperatures are in the unit of your Predheat temperature sensors, and dashed lines are predictions:

- **PredHeat** shows the indoor, outdoor, target and volume temperatures and the heating energy, with Predheat's predictions of each and its heating target. There is a gap in the heating target while the heating is due to be off. Choose a 12, 24 or 48-hour forecast.
- **PredHeat cost** shows the heating cost so far today and the predicted cost, in the same units as your energy rates.
- **PredHeat calibration** shows how well Predheat predicts. It draws the predictions made 1, 2 and 8 hours ahead at the time they were for, against what then happened, since midnight yesterday. Choose **Temperature** or **Energy**; energy has no 2-hour line.

The **Savings** chart is drawn from Home Assistant's history, which keeps 10 days by default. When the recorded savings don't reach back over the range you chose, the chart starts at the first recorded day and a note above it says which day that is. To see more, [increase `purge_keep_days`](apps-yaml.md#days_previous); the extra days build up from then on.

All modern Chart.js charts can be explored directly: zoom with the **+** and **−** buttons under the chart, by pinching, or by holding Ctrl while you turn the mouse wheel. Drag sideways to pan, and double-click the chart or select **Reset** to restore its original range. Scrolling or swiping up and down over a chart moves the page. **Show as table** swaps the chart for its values, one row for each time, and **Show as chart** goes back.

### Tariff helper

The modern Config view includes a tariff helper which reviews Predbat's current configuration controls and its published import and export prices. It is a review tool: it does not change the tariff source, edit `apps.yaml`, or apply a setting until you select **Apply**.

The helper reads the current and next 48 hours of rates from the same data used by the Rates chart. It classifies the import tariff as:

- **Dynamic** when any import price is negative, or when at least eight distinct prices are published (rounded to 0.1 in the configured minor currency unit).
- **Time of use** when there is more than one import price, or the difference between the lowest and highest price is at least 4 per kWh.
- **Flat** when neither of those conditions applies.

Export prices are treated separately. An export tariff is considered variable when its highest and lowest prices differ by at least 3 per kWh. If Predbat has no future export-rate data, the helper reports it as unavailable and makes no export suggestions.

The helper can suggest changes to these existing Predbat controls when they are available:

| Control | Flat or time-of-use suggestion | Dynamic or variable suggestion |
| --- | --- | --- |
| **Combine Charge Slots** | On, so adjacent low-price periods form one practical window | Off, preserving individual half-hour prices |
| **Set Charge Low Power Mode** | On, spreading charging across a known low-price window | Off, concentrating charging into the cheapest periods |
| **Combine Export Slots** | On when export prices are broadly flat | Off when export prices vary, preserving individual peaks |
| **Set Export Low Power Mode** | On when there is little price benefit from exporting faster | Off when export prices vary, concentrating export into the most valuable periods |

Only controls whose suggested value differs from their current value are shown. Each suggestion displays the exact current and proposed values with a reason, and is selected individually so you can exclude any change before applying the remainder. Applying the selection updates the normal Home Assistant configuration entities through the same Config API as the controls below it.

The tariff helper does not calculate a personalised saving or analyse historical household consumption. Predbat's normal optimiser already combines the selected controls with the load forecast, solar forecast, battery losses and available capacity when it builds the plan; the helper only chooses sensible control behaviour for the shape of the published tariff.
