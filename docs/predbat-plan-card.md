# Predbat Plan card

Predbat can create its own plan card which can be added to your Home Assistant dashboard.

At a glance, the Predbat plan shows you the plan going forward for home demand, EV charging, iBoost and your battery, and any actions that Predbat is planning to take.

## Displaying the Predbat plan

Firstly install the [HTML template card](https://github.com/PiotrMachowski/Home-Assistant-Lovelace-HTML-Jinja2-Template-card) from the [Marketplace](install.md#hacs-and-the-marketplace) on Home Assistant 2026.11 or newer:

- Go to **Settings** → **Marketplace** and search for 'HTML'
- Click on 'HTML Jinja2 Template card', select **Install**, check the version and select **Install** again
- Reload your browser to load the new dashboard resource

Or, on Home Assistant 2026.10 or older, install it in HACS:

- In HACS, click on Frontend
- Click the blue *Explore and download repositories* button and type 'HTML'
- Click on 'HTML Jinja2 Template card', then click the blue 'Download', then 'Download' again to install it
- When prompted to 'reload your browser', click 'Reload'

*NB: Do not install the very similarly named 'Lovelace Html card', it won't work!  You must install the 'HTML Jinja2 Template card'.*

Next, on a Home Assistant dashboard, click the blue 'Add card', scroll down the list of cards to the bottom and click 'Manual',
delete the template card configuration and copy/paste the following to display the Predbat plan:

```yaml
type: custom:html-template-card
title: Predbat plan
ignore_line_breaks: true
content: |
  {{ state_attr('predbat.plan_html', 'html') }}
```

You should see something like this:

![image](images/predbat-html-plan.png)

If you get an error 'Custom element doesn't exist: html-template-card' then you've not installed the Jinja2 template card correctly from the Marketplace (or HACS).

## Understanding the Predbat plan

For every period (slot) that Predbat has planned for (the *forecast_hours* setting in `apps.yaml`), the Predbat plan shows:

- The import rate in currency minor unit (pence, cents, etc) for that slot
- The export rate in currency minor unit (pence, cents, etc) for that slot
- What 'status' Predbat will be in (e.g. Charging, Discharging)
- Any limit applied (e.g. charging to 70%)
- Forecast Solar generation (from Solcast)
- Forecast house load (from your historical load data)
- Planned car charging (if car charging is configured in Predbat)
- Planned iBoost immersion heating (if iBoost is configured)
- What the battery SoC will be at the start of the slot
- The forecast cost for the half-hour slot
- A running total cost
- Forecast CO2 Carbon intensity and Carbon footprint emitted by the grid's electricity generation, and the direction of travel over the slot (if carbon forecasting is enabled)

Rate symbols (import and export):

- ? &#8518; - Rate that has been modified based on **input_number.predbat_metric_future_rate_offset_import** or **input_number.predbat_metric_future_rate_offset_export**
- ? &#x2696; - Rate that has been estimated using future rate estimation data (e.g. Nordpool)
- &#61; - Rate that has been overridden by the user's `apps.yaml`
- &#177; - Rate that has been adjusted with a rate offset in the user's `apps.yaml`
- &dollar; - Rate that has been adjusted for an Octopus Saving session or Axle event
- ? - Rate that has not yet been defined and the previous day's data was used instead

Battery SoC symbols:

- &rarr; - Current SoC expected to remain level
- &searr; - Current SoC expected to fall
- &nearr; - Current SoC expected to rise
- &#127785; - The slot is inside an active [weather alert](apps-yaml-advanced.md#weather-alert-system), so Predbat will try to keep the battery at or above the alert's `keep` percentage
- &#9998; - A [manual SoC target](customisation.md#manual-control) (minimum SoC, set with **select.predbat_manual_soc**) applies to the slot
- &#11015; - A [manual SoC maximum](customisation.md#manual-control) (SoC ceiling, set with **select.predbat_manual_soc_max**) applies to the slot

On the plan in the Predbat web interface, where you can click the SoC % cell to set or clear a manual SoC target or maximum, the cell also repeats the override after the SoC value:
a 'Forced' (&#8526;) for a manual SoC target and a second down arrow (&#11015;) for a manual SoC maximum.

Cost symbols:

- &rarr; - Current cost expected to remain level
- &searr; - Current cost expected to fall (due to export)
- &nearr; - Current cost expected to rise (due to import or standing charge)

Explaining each column in the Predbat plan in more detail:

- **Time** - Predbat plans your home, solar and battery load in (by default) 30-minute slots, on the :00 and :30 minutes past each hour.
The Predbat slots are therefore aligned to Octopus Agile slots or rate change times on any other tariff.
The slot length defaults to being 30 minutes long, but can be changed by setting **[plan_interval_minutes](energy-rates.md#plan-interval)** in `apps.yaml`.

- **Import** - The import rate for that time slot in currency minor unit (pence, cents, etc).<BR>
The rate will be coloured Blue if the price is zero or negative,
Green if the rate is less than the import rate threshold,
Red if the rate is more than 1.5 times the import rate threshold,
and Yellow if the rate is between 1 and 1.5 times the import rate threshold.<BR>
See the [Predbat customisation guide](customisation.md#battery-margins-and-metrics-options) for an explanation of the import rate threshold (and overriding it), but in essence
Predbat will consider blue and green-coloured slots as preferred candidates for importing, yellow and red (higher rates) will not.<BR>
If battery charging is planned by Predbat for a particular slot, the import rate for that slot will be highlighted in bold text.

- **Export** - Similarly, the export rate for that time slot in currency minor unit (pence, cents, etc).<BR>
The rate will be coloured White if the price is less than the export rate threshold,
Yellow if it is more than the export rate threshold,
and pale Red if the rate is more than 1.5 times the export rate threshold.<BR>
So in essence, Yellow and Red coloured export rates will be considered as priorities for exporting, and White will not.<BR>
If battery discharging is planned by Predbat for a particular slot, the export rate for that slot will be highlighted in bold text.

- **State** - [Predbat's status](what-does-predbat-do.md#predbat-status) controls whether the battery is charging, discharging to support house load (Demand mode),
discharging and force exported, or being held at the current level.<BR>
Alongside the state is an arrow which points upwards if the battery SoC is increasing (i.e. charging), to the right if the battery SoC remains constant,
or downwards if the battery SoC is decreasing (i.e. discharging).<BR>
On a Demand slot (or the part of a slot before an export starts), a car (&#128663;) replaces the arrow when the plan holds the battery for a charging car for at least half of that time:
Predbat controls charge windows, *switch.predbat_car_charging_from_battery* is Off, and the car either has a charging slot
(and is below its charge limit, unless Octopus Intelligent plans it with *switch.predbat_octopus_intelligent_consider_full* Off) or is reporting *car_charging_now*.
House load that solar does not cover then comes from the grid rather than the battery.
In the Yesterday view the car shows where Predbat's recorded status was "Hold for car" for at least half the slot.<BR>
If Predbat's plan has been over-ridden and the [slot has been manually controlled](customisation.md#manual-control) to be a Charging slot, Discharging or Idle,
then alongside the State and battery SoC arrow will be an upside down 'F' (&#8526;) indicating it is a 'Forced' activity.<BR>
The slot will be coloured Green for Charging, Yellow for Discharging, Silver Grey for Freeze Charging, Dark Grey for Freeze Discharging, Pale Blue for Hold Charging or White for Idle.<BR>
NB: The Predbat plan is shown in (by default) 30-minute time slots, but Predbat actually plans battery activity in 5-minute segments within the slot.
If the Home Assistant control *switch.predbat_calculate_export_oncharge* is set to True,
then within a slot (and depending on import and export rates), Predbat could potentially plan for there to be both
charging and discharging activity - if Predbat plans this, the state will show as both Charging and Exporting in the same slot.

- **Limit %** - Alongside any battery activity (charging, discharging, etc) there will be a SoC limit. This limit is what the SoC is planned to be at the end of the slot.
e.g. 'Charge&nearr; 70%' is charge to 70% SoC, and 'Exp&searr; 4%' is force exporting the battery to the 4% reserve level.<BR>
If Predbat is planning a slow charge or slow export then the limit will be preceded by a snail symbol (&#x1F40C;) and will be shown as 'limit.tens_of_percentage_rate_reduction'. e.g.: 16.3 means limit of 16% and charge/discharge at 70% of normal rate.

- **PV kWh** - The predicted solar forecast for the half-hour slot, estimated from the [Solcast Forecast](apps-yaml-forecasts.md#solcast-solar-forecast).<BR>
If the PV forecast is above 0.2kWh for the slot it will be coloured Melon Red with a little sun symbol, above 0.1kWh it will be Yellow with a sun symbol,
otherwise, it will be Silver-Grey.<BR>
With [curtail_on_negative_export_price](customisation.md#curtailment-on-a-negative-export-price) on, a slot where Predbat expects some of the solar to be held back is coloured Lilac instead, whatever its size.
That is a slot with a negative export price where the export block leaves solar the house and battery can't take (or, in **solar_production_off**, where the PV is off),
or in **curtail_excess_and_negative_buy**, a slot in a charge window with a negative import price, where the PV is off (or limited, on a hybrid inverter that needs it to reach the charge target) so the house and battery import at a rate that pays.
A negative-price slot whose solar is all used is not coloured Lilac.

- **Load kWh** - The predicted house load for the half-hour slot, estimated as a weighted average of the number of [days_previous](apps-yaml.md#basics)
[Historical data](apps-yaml.md#historical-data) from your inverter or other house load sensor.<BR>
If the load forecast is 0.5kWh or above for the slot it will be coloured Orangey-Red, from 0.25kWh to 0.5 it will be coloured Yellow,
above 0 to 0.25, it will be Light Green, and if zero, it will be coloured White.

- **Clip kWh** - (Only shown if **switch.predbat_plan_debug** or the web interface's [Show debug](#debug-mode-for-predbat-plan) is turned on), shows the total amount of energy predicted to be lost due to clipping either due to your inverter not being able to handle all the PV that
has been generated (due to lack of AC capacity or DC charging), or due to an export limit being set.<BR>
If the amount of solar clipping predicted to occur in that slot is more than 0.1kWh then the kWh will be coloured Orange, if its more than 0.01kWh it will be coloured Yellow, otherwise, it will be White.

- **XLoad kWh** - (Only shown if **switch.predbat_plan_debug** or the web interface's [Show debug](#debug-mode-for-predbat-plan) is turned on), shows the load forecasts that feed into **Load kWh**, before load scaling and other adjustments.
This is ML load prediction's forecast when **load_ml_source** is on, or the automatic forecast from past days (**days_previous_auto**), plus any sensors set in **load_forecast**, such as PredAI or PredHeat.
If there is more than one, they are shown separated by commas

- **Car kWh** - The total predicted car charging for the half-hour slot. This column will only be shown if *num_cars* is 1 or more.<BR>
If the car is planned to be charged in that slot then the kWh will be coloured Yellow, otherwise, it will be White.

- **iBoost kWh** - The energy planned for solar diverter immersion heating such as iBoost or MyEnergi Eddi.
This column will only be shown if *switch.predbat_iboost_enable* is set to True.<BR>
If the solar diverter is planned to be on in that slot then the kWh will be coloured Yellow, otherwise it will be White.

- **SoC %** - The estimate of battery State of Charge percentage *at the start* of the time slot
together with an arrow pointing up, to the right or downwards to indicate whether the battery SoC is increasing, remaining constant or decreasing during the time slot.<BR>
The 'SoC %' can be read in conjunction with the 'Limit %'; the SoC column gives the estimated SoC at the beginning of the slot,
the Limit column the estimated SoC at the end of the slot.<BR>
A cloud with lightning (&#127785;) before the arrow means the slot is inside an active [weather alert](apps-yaml-advanced.md#weather-alert-system),
a pencil (&#9998;) means a manual SoC target applies to the slot, and a down arrow (&#11015;) means a manual SoC maximum applies to it.<BR>
If the SoC is 50% or greater it will be coloured Green, 20% or greater, Yellow, and if less than 20%, Orangey-Red.

- **Cost** - The estimated cost in currency minor unit (pence, cents, etc) for the time slot together with an arrow indicating whether the total cost today is increasing, staying flat or decreasing.<BR>
If the cost for the slot is 10p or more it will be coloured Orangey-Red, &frac12;p or more it will be coloured Yellow, -&frac12;p or less it will be coloured Green,
otherwise, it will be coloured White.

- **Total** - The total cumulative cost so far for 'today' at the start of the slot, including the standing charge.
At midnight tonight this cumulative cost will be incremented by the daily standing charge (or zero if metric_standing_charge wasn't set in `apps.yaml`).<BR>
Due to the way Predbat works, the total cost is always reported (in Predbat output entities, this HTML plan, in the [Apex charts](creating-charts.md), etc) as starting from midnight today and adding on from there into the future - it does NOT reset to zero at midnight.
The one exception is the plan table in the modern web interface, which restarts the total at each midnight when [switch.predbat_plan_daily_cost](customisation.md#calculation-options) is turned On.<BR>
Looking at the sample Predbat plan above as an example, the plan starts at 10:00 with the total cost today already being £3.13. The house load is then fully met through the day and evening
by the battery (with some PV top-up charging) so the total cost remains constant at £3.13.<BR>
In the 22:30 and 23:00 slots there is a little grid import, and then at 23:30 there's grid import and the battery starts to be charged.
As you can see the Total continues to increase in the plan past midnight with each Total being the Total from the preceding slot plus the Cost estimate from the preceding slot - a reminder that Total gives the running total *at the start* of the slot.<BR>
The total cost is always coloured White.

- **CO2 (g/kWh)** - The estimated CO2 Carbon intensity emitted by the grid when generating electricity at the start of the slot.
This column will only be shown if *switch.predbat_carbon_enable* is set to True.<BR>
The CO2 value will be coloured according to how high the carbon footprint intensity is: greater or equal to 450g/kWh it will be deep red; greater or equal to 290, dark red;
then golden orange from 200 upwards; yellow from 120; green from 40 and light green if less than 40.

- **CO2 (kg)** - The estimated CO2 Carbon footprint that the grid will emit generating electricity at the start of the slot and the direction of travel over the slot.
This column will only be shown if *switch.predbat_carbon_enable* is set to True.<BR>
The carbon amount in kg will be coloured according to the direction of travel over the slot; if the carbon value rises by 10kg or more it will be orange with an upward arrow;
if falling by 10kg or more it will be green with a downwards arrow, and in the middle, white with a horizontal arrow.

- **Debug** - (Only shown on the plan's [History view](web-interface.md#plan-view)) A download link to the [debug history snapshot](customisation.md#debug-history) captured for that exact time slot, if one was retained, labelled with the time it was taken. Empty if no snapshot was captured for that slot.

Hovering over a cell shows what that value would be in the plan's [pessimistic and optimistic scenarios](customisation.md#scaling-and-weight-options),
one line per scenario. In the web interface's plan view this works on the PV, Load, SoC %, Cost and Total columns; on the `predbat.plan_html` card, on the SoC % column only.
A tooltip only appears when a scenario changes that cell's value as shown, and a scenario whose weight (`pv_metric10_weight` or `pv_metric90_weight`) is 0 is left out.

## Debug mode for Predbat Plan

If [Predbat expert mode](customisation.md#expert-mode) is turned on then a number of additional controls and switches are made available in Home Assistant.

If **switch.predbat_plan_debug** is then turned on then the Predbat plan shows additional 'debugging' information for the import rate, export rate, load and PV columns, and the clip kWh column described above.
In the web interface you can show the same information without expert mode: see [Show debug](web-interface.md#restart-predbat-and-use-the-debug-panel) for the modern interface, or tick **Show Debug** on the classic plan page.

The Predbat plan will now look like this with plan_debug turned on:

![IMAGE](images/predbat-html-debug-plan.png)

Import and Export rates will now show the actual rate (according to how you have set up the [energy rates](energy-rates.md)) and also in brackets the *effective* import or export rate.

The *effective rate* takes into account [battery and inverter energy losses](customisation.md#battery-loss-options) for charging and discharging and converting from DC to AC and vice-versa.
Note that the Cost and Total columns are always based on the actual Import and Export rate.

Using the above debug plan as an example:

- At 22:30 the battery is being charged. The actual import rate is 14.07p, but after conversion losses to store the grid AC into the DC battery,
the energy being put into the battery has effectively cost 14.81p - for every 1kWh of AC grid import you don't get 1kWh of DC stored in the battery,
so 1kWh of battery charge has effectively cost slightly more than the import rate.

- At 00:30 the battery is being force exported and excess energy (above the estimated house load of 0.47kWh) will be exported.
The actual export rate is 18.22p but after losses converting the stored DC battery charge into AC to supply the home and export it,
the energy being exported has effectively only earned 17.31p - it will take slightly more than 1kWh of stored DC battery charge to get 1kWh of AC to use or export
so each discharged and exported kWh earns slightly less.

- Putting these together, at 00:00, the effective import rate (after losses) is 13.93p, the effective export rate is 17.31p,
so even though battery and inverter conversion losses have been incurred, there is still a 3.38p profit per kWh and
Predbat plans to charge and then export the battery in the same slot to generate that profit.

With debug mode turned on, the Load column shows the predicted load in kWh for the half-hour slot and in brackets the modelled load variance value using the [load variance model](customisation.md#cloud-coverage-and-load-variance).

The PV column in debug mode changes shows the predicted PV generation in kWh for the half-hour slot and the Solcast 10% forecast in brackets.
Note that Predbat's forecasted PV generation already contains a **input_number.predbat_pv_metric10_weight** [weighted value of the Solcast 10% forecast](customisation.md#scaling-and-weight-options).

Note that the values in brackets in the load and PV columns are each only shown if they are non-zero.

The debug mode on the Predbat plan can be quite useful to understand from the import and export rates *after conversion losses*, why Predbat plans to charge or force export the battery.
There's a further [explanation of the Predbat forecast and plan](faq.md#the-plan-doesnt-charge-or-discharge-when-i-expect-it-to) in the FAQ's.

## Customising and Reformatting the Predbat Plan

A couple of additional independent front-end Home Assistant components have been created by the Predbat community, the 'Predbat Table Card' in the [Marketplace](install.md#hacs-and-the-marketplace) (or HACS on Home Assistant 2026.10 or older), that gives additional customisation and configuration options
to tailor how the Predbat plan looks and are highly recommended if you want to change the standard plan look and feel:

- Change the sequence of columns and which columns are shown in the plan
- Restyle the columns, or retain the Predbat original colour scheme
- Add end of day total row
- Reset Total Cost to zero at the start of each new day
- Easily change Predbat's planned activity for a slot by clicking on the slot time, then selecting Demand, Charge, Export, Freeze Charge or Freeze Export
- Apply custom light/dark themes
- Show the weather forecast alongside the plan
- Display different columns for different screen widths, e.g. less detail on a phone, more on a tablet/PC

![image](images/predbat-table-card.png)

The original [Predbat Table Card](https://github.com/pacemaker82/PredBat-Table-Card) which is now no longer being actively developed, and the recently released [Predbat Table Card Next](https://github.com/llbbdd/Predbat-Table-Card-Next).

Please give them a try.

## PV Prediction summary

The same author of the Predbat Table Card has produced a nice visualisation for the Solar Forecast for the next few days:

![image](images/pv-card-preview.png)

See the [PV Card Preview repository](https://github.com/pacemaker82/PV-Card-Preview)

## Predbat Card

[Predbat Card](https://github.com/mimikm/Predbat-Card) is an independent community card that gives an at-a-glance overview of Predbat on your dashboard:

- Status header with Predbat status, mode and last update
- Overview tiles for battery SoC, what the battery is doing now, cost today, predicted saving today, and the next charge and export windows
- Battery forecast chart (Predbat plan vs baseline), grid import & export chart and energy rates chart
- Colour-coded plan timeline, upcoming actions and an expandable plan table
- Visual editor with all Predbat entities prefilled
- Six visual styles, light/dark override and adjustable text size

![image](https://github.com/mimikm/Predbat-Card/blob/main/images/styles-light.png?raw=true)

Install it as a custom repository (Dashboard) with the link `https://github.com/mimikm/Predbat-Card`:
on Home Assistant 2026.11 or newer use **Add from link** in the [Marketplace](install.md#hacs-and-the-marketplace), or on 2026.10 or older add it to HACS as a custom repository.

## Predbat Visual Timeline Card

[Predbat Visual Timeline Card](https://github.com/peterbuch4/predbat-visual-timeline) is an independent community card that brings a version of the web interface's plan timeline to your Home Assistant dashboard:

- Overview tiles for battery SoC, cost today, an optional savings sensor, and the next charge and export windows
- Colour-coded plan timeline of charge, hold, demand, export and freeze slots, with Octopus Power Down / Power Up and Axle VPP events marked
- Predicted SoC chart, current import and export planning rates, upcoming actions and an expandable detailed plan

![Predbat Visual Timeline Card](images/predbat-visual-timeline.png)

It reads the plan from `predbat.plan_html`, so it needs no extra template sensors or recorder changes, and it is read-only: it doesn't control Predbat or your inverter.
It currently formats times, money and rates for the UK (Europe/London time, £ and p/kWh).

Install it as a custom repository (Dashboard) with the link `https://github.com/peterbuch4/predbat-visual-timeline`:
on Home Assistant 2026.11 or newer use **Add from link** in the [Marketplace](install.md#hacs-and-the-marketplace), or on 2026.10 or older add it to HACS as a custom repository.
Then add the **Predbat Visual Timeline** card to your dashboard (in a Sections view, use a wide section), or add it in YAML:

```yaml
type: custom:predbat-visual-timeline
```

See the card's repository for its optional settings (your own battery SoC, battery capacity and savings sensors) and troubleshooting.

## Predbat Savings Card

[Predbat Savings Card](https://github.com/peterbuch4/predbat-savings-card) is an independent community card, a companion to the [Predbat Visual Timeline Card](#predbat-visual-timeline-card),
that shows the financial benefit of Predbat's optimisation separately from the overall value of your solar and battery system:

- Total Predbat savings, average daily savings and the date tracking began
- Yesterday's real and battery-adjusted Predbat savings, and yesterday's actual energy cost against Predbat's simulated alternatives
- Total system savings compared with having no solar or battery
- 7-day, 30-day, 1-year and lifetime history views, with partial history clearly labelled
- Visual editor, with a custom title, currency (automatic or a chosen ISO currency, falling back to GBP) and optional entity overrides

![Predbat Savings Card](images/predbat-savings-card.jpg)

It reads Predbat's own [cost saving sensors](output-data.md#cost-saving-data) (`predbat.savings_total_predbat`, `predbat.savings_total_pvbat`, `predbat.savings_total_actual`,
`predbat.savings_yesterday_predbat` and `predbat.savings_yesterday_pvbat`), so it needs no extra helpers or template sensors, and it is read-only.
If you run Predbat with a different `prefix`, set it (or the individual entities) in the card's settings.

Predbat's savings are the extra benefit of its optimisation over a simulated baseline that already charges the battery at the cheapest rate, not everything your solar and battery save you,
and the total system savings already include them, so don't add the two totals together. The figures are Predbat's estimates, not supplier bills.

The history views use Home Assistant's recorder history of `predbat.savings_total_predbat`. If your recorder only keeps the entities you list,
add it to your existing `include` list (see the [recorder example in the FAQ](faq.md#predbat-is-causing-exceed-maximum-size-warning-messages-in-the-home-assistant-core-log)):

```yaml
recorder:
  include:
    entities:
      - predbat.savings_total_predbat
```

A history period only shows what your recorder has kept: a 1-year view needs a year of recorder history, not just a year-old install. The lifetime total always comes from Predbat itself.

Install it as a custom repository (Dashboard) with the link `https://github.com/peterbuch4/predbat-savings-card`:
on Home Assistant 2026.11 or newer use **Add from link** in the [Marketplace](install.md#hacs-and-the-marketplace), or on 2026.10 or older add it to HACS as a custom repository.
Then add the **Predbat Savings Card** card to your dashboard, or add it in YAML:

```yaml
type: custom:predbat-savings-card
```

See the card's repository for manual installation, its optional settings and troubleshooting.
