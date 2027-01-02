# What does Predbat do?

Predbat is a home battery automation program.

It runs every 5 minutes and, by default, forecasts 48 hours ahead (configurable via forecast_hours),
with the plan typically covering at least 24 hours after the first charge slot (forecast_plan_hours).

Predbat will automatically decide when to charge and discharge your battery to achieve the best (lowest) cost spend within the parameters you have set.
It uses the solar production forecast from Solcast, Open-Meteo, or Forecast.solar combined with your historical energy usage to make this prediction.

- The output is a prediction of the battery levels, solar generation, house load, charging activity, discharging activity, costs and import and export amounts based on (by default) 30-minute slots.
- Costs are based on energy pricing data, either manually configured (e.g. 7p from 11pm-4pm and 35p otherwise) or taken from your supplier
    - Octopus Energy, either directly through their API or via the Home Assistant integration.
    - Kraken, for EDF and E.ON Next.
    - Energidataservice and Strømligning for Denmark, Nordpool and other spot-rate sensors elsewhere - see [Energy rates](energy-rates.md).
    - Both import and export rates are supported.
    - Intelligent Octopus is also supported and takes into account allocated charging slots.
    - [Axle VPP](energy-rates.md#axle-vpp) export events are supported, with Predbat standing aside for the duration of an event.
- The solar forecast used is the central scenario from Solcast/Open-Meteo/Forecast.solar (50%) with a configurable weighting towards the more pessimistic (10%) scenario.
- Predbat automatically programs your inverter with the appropriate charging and discharging controls. Both Hybrid inverters and AC-coupled inverters are supported by Predbat.
- Automatic planning of export slots is also supported, when enabled Predbat can start a forced discharge of the battery if the export rates are high and you have spare capacity.
- Historical load data is used to predict your consumption, optionally car charging load can be filtered out of this data.
- Predbat can be configured to manage the charging of your EV or to use a Solar Diverter, and take into account these loads on the house during these periods.
- Multiple inverter support is included but depends on all inverters running in lockstep.
- Load can be predicted from your history, or by a [neural network trained on it](load-ml.md) that also learns time-of-day and day-of-week patterns.
- [Compare](compare.md) prices your actual usage against different tariffs, so you can see whether switching would pay.
- [What If](annual-prediction.md) projects a whole year under four scenarios — no PV or battery, PV only, PV and battery on a timer, and PV and battery with Predbat — and works out install costs and payback. It needs no hardware and no configured Predbat, so it answers "is this worth buying?" as well as "was mine worth it?".

## Terminology

### Basic terminology

- **SoC** - State of Charge - the % or kWh level of charge of your battery
- **Target SoC** - The target level that the battery is being charged to, e.g. we target 100% SoC means the battery is being charged to full
- **Charge Limit** - Another word for Target SoC
- **Load** - The energy your home is using to power your equipment e.g. oven, lights or electric car charging
- **Grid** - Your electric supply outside the house
- **Import** - Electricity drawn from the grid to be used in the home or to charge the battery
- **Export** - Electricity from your home from the battery or solar which is sent to the grid
- **Demand** - Demand Mode is when the battery covers the house load and charges from solar, to avoid importing or exporting (some systems call this ECO Mode).
- **Charging** - When your battery is charging, in Predbat this refers to force charge (from the grid).
- **Discharge** - The opposite of charge, when the battery is discharging.
- **Exporting** - When your battery is force discharging to create an export, in Predbat this refers to force export.
- **Export Limit** - When your battery is being force exported the export limit is the % battery level where the discharge will stop if reached.
- **PV** - Solar power that is generated in your home. Can also refer to a prediction of the solar for the day, by default is the 50% scenario (most likely generation).
- **Inverter** - The box that converts DC energy from solar or your battery into AC power for your home and the grid.
The inverter also converts AC power from the grid into DC to charge a battery.
- **Hybrid inverter** - An inverter that can charge a battery from solar directly using DC power as well as charging it from AC power from the grid
- **AC Coupled** - A battery that comes with its own inverter and is always charged or discharged with AC (using an internal inverter)
- **Micro Inverters** - Small inverters that are fitted in line with the DC solar panels and produce AC power on a per-panel basis. Typically used with an AC-coupled battery.
- **Slot** - A period of time where Predbat acts e.g. charging. In Predbat everything is a multiple of 5 minutes
    - Charge slots are always in multiples of the [plan interval duration](energy-rates.md#plan-interval), default is 30 minutes, and align to the interval time boundaries to match the way energy rates are allocated
    - Discharge slots can be any multiple of 5 minutes and always finish on a plan interval (default 30-minute) boundary.
- **Low-rate slot** - A time period where the import rate is below a threshold, making it suitable for charging.
By default Predbat automatically calculates this threshold based on future import rates.
You can adjust the threshold using **input_number.predbat_rate_low_threshold** (_expert mode_) - see [Battery margins and metrics options](customisation.md#battery-margins-and-metrics-options).
- **High-rate slot** - A time period where the export rate is above a threshold, making it suitable for forced export.
By default Predbat automatically calculates this threshold based on future export rates.
You can adjust the threshold using **input_number.predbat_rate_high_threshold** (_expert mode_) - see [Battery margins and metrics options](customisation.md#battery-margins-and-metrics-options).
- **Loss** - Refers to energy lost in your system due to heat or other factors.

- **PV10** - A prediction of the 10% scenario for solar, this is like a worst case, occurs 1 in 10 days
- **PV90** - A prediction of the 90% scenario for solar, this is like a best case, occurs 1 in 10 days
- **Base** - Usually refers to the expected outcome if Predbat takes no further action, meaning just what is currently configured on your inverter.
- **Best** - The best plan that Predbat could come up with, as in what it will do (assuming Read-only is off)
- **Actual** - Used to refer to what has already happened in the past.
- **Base10** - The base scenario but with the 10% outcome for Solar and Load (worst case)
- **Charge Limit Base** - This is the target charge % in the Base plan (what is currently set on your inverter)
- **Best10** - The best plan but with the 10% outcome for Solar and Load (worst case)
- **Charge Limit Best** - This is the target charge % in the Best plan (what is currently set on your inverter)
- **Export Limit Best** - This is the target to force export to in % in the Best plan.
- **Best SoC Keep** - The amount of battery you want to keep in the plan that Predbat has made

### Predbat modes

When you first install Predbat it will be in 'Monitor' mode.

You can configure Predbat's mode of operation using the drop-down menu in **select.predbat_mode**.
You will find a full description of [Predbat Modes](customisation.md#predbat-mode) in the Customisation Guide.

Once you are ready for Predbat to take control move this setting to one of the active control modes.

What Predbat writes to the inverter in each mode:

- **Monitor** - Predbat does not plan or control any charging or discharging, and does not change the inverter's charge or export windows.
It also does not change the inverter's pause mode, with one exception: [Freeze Export during Demand](customisation.md#freeze-export-during-demand), if turned on, which can pause charging.
When that switch is turned off again, Predbat releases the pause it set on its next cycle. It only releases a pause it set itself, so a pause you set by hand is left alone;
if Predbat restarts while it is holding the pause, it no longer knows it set it, so turn the pause off yourself if the switch goes off after a restart.
[Inverter balancing](customisation.md#balance-inverters), if enabled, can still take an inverter's charge or discharge rate to 0 in this mode, but it does not write the pause mode.
- **Control SoC only** - Predbat only sets the battery's target SoC (the % the battery charges up to).
It does not program charge or export windows, does not set the charge or discharge rate (so there is no low power charging in this mode), and does not switch charging or discharging on or off.
The inverter charges up to the target using its own schedule and settings.
The inverter's pause mode is not changed either, unless a pause is needed by [Freeze Export during Demand](customisation.md#freeze-export-during-demand), which is released again as in Monitor.
[Inverter balancing](customisation.md#balance-inverters) can still take a rate to 0 in this mode, but it does not write the pause mode.
- **Control charge** and **Control charge & discharge** - Predbat also programs the charge windows (and the export windows in Control charge & discharge),
and sets the charge and discharge rates, and the pause mode on inverters that have one, including when [inverter balancing](customisation.md#balance-inverters) holds a rate at 0.

### Predbat status

The current Predbat status is reported in the Home Assistant entity **predbat.status**:

- **Demand** - This is the default, the load will be covered by solar and/or battery. Excess solar will charge the battery or be
exported if the battery is full. This is described as 'Eco' Mode for GivEnergy inverters but other inverters use different terminology.

- **Demand (Holiday)** - Predbat is in Demand mode, and additionally [Holiday Mode](customisation.md#holiday-mode) is active.

- **Charging** - The battery charges from the grid and the grid also covers any load. Solar power will also be used to charge the battery.

- **Freeze charging** - The battery is charging but the current battery level (SoC) is frozen (held). Think of it as a charge to the current battery level.
The grid or solar covers any house load. If there is a shortfall of Solar power to meet house load, the excess house load is met from grid import,
but if there is excess Solar power above the house load, the excess solar will be used to charge the battery,

- **Hold charging** - A type of charge where the target SoC % is the same or lower than the current SoC %. This is similar to charge freeze, but it is selected as a result of planning, and cannot be manually selected. With **switch.predbat_set_discharge_during_charge** on (the default), a battery above the target still covers the house until it is within 1% of the target, and then holds there. On an inverter that cannot hold at the target using its reserve or a pause, and has no target SoC, Predbat runs in demand mode with no charge window until the target is reached.

- **No Charge** - A charge where the target SoC % is lower than the current battery SoC level so there will be no charging unless the usage is unexpectedly high.

- **Exporting** - The battery is being force-discharged. The house load will be covered by the battery and any excess is exported to the grid. Any solar generated will be exported.

- **Freeze exporting** - The battery is in demand mode, but with charging disabled.
The battery or solar covers the house load. As charging is disabled, if there is excess solar generated, the current SoC level will be held and the excess solar will be exported.
If there is a shortfall of generated solar power to meet the house load, the battery will discharge to meet the extra load.

- **Demand [Freeze exporting]** - Predbat's Demand mode has been overridden and Predbat is set to Freeze exporting mode.  See [Freeze Export during Demand](customisation.md#freeze-export-during-demand).

- **Hold exporting** - The plan was to force export but the minimum battery level was reached and thus the battery is kept in Demand mode.
If the battery level again gets above the threshold it will be changed back to Export mode.

- **Cross-charging** - On a multi-inverter system, at least one inverter is in a charge-side state (Charging, Freeze charging or Hold charging) while another is in an export-side state (Exporting, Freeze exporting or Hold exporting) at the same time. This includes the case where both sides are merely holding at their target (e.g. Hold charging + Hold exporting), with no current actually flowing, not just active charging/exporting.
This is shown explicitly rather than the headline status just reflecting whichever inverter was processed last, so real disagreement between inverters is visible instead of hidden.
If inverters only disagree on sub-state within the same side (e.g. one still actively Charging while another has reached Hold charging), the most active sub-state is shown instead, since Cross-charging specifically means disagreement across the charge/export divide, not within one side.

- **Hold for car** and **Demand, Hold for car** - A car is charging (either Predbat-led or Octopus-led), the battery is in Demand mode,
but is set to prevent discharging into the car (requires **switch.predbat_car_charging_from_battery** to be Off, the default).

- **Hold for iBoost** and **Demand, Hold for iBoost** - iBoost is active, the battery is in Demand mode, but is set to prevent discharging into the iBoost (requires **switch.predbat_iboost_prevent_discharge** to be set to On).

- **Read-Only** - Predbat is in [read-only mode](customisation.md#manual-control), the plan will be produced and updated but no instructions will be sent to the inverter to charge or discharge.

- **Read-Only (Axle)** - Predbat is in [read-only mode for the duration of an Axle VPP export event](energy-rates.md#axle-vpp), and will automatically return to a normal execution mode at the end of the Axle event.

- **[Alert]** will be appended to the Predbat status if an [Alert is active](apps-yaml-advanced.md#weather-alert-system).

- **Calibration** - The inverter is calibrating the batteries.
On GivEnergy systems the battery state of charge (SoC) level has to be calibrated by performing a full battery discharge and then a full charge
so that the voltage levels associated with empty and full SoC can be determined.
Predbat will pause executing the plan until the calibration automatically finishes - see [Calibration FAQ](faq.md#warn-inverter-is-in-calibration-mode).

- **Error** - If there is a configuration error or other problem, you should check the [Predbat log file](output-data.md#predbat-logfile) for more details.

- **Warn: ... [Exporting]** - A warning or error that was reported while Predbat carried out its plan, followed in square brackets by the status above that the plan update ended in - for example `Warn: Return bad float value unavailable from car_charging_soc [Exporting]`.
Predbat still carried out that status; the warning says something else needs attention, so check the [Predbat log file](output-data.md#predbat-logfile).
A warning or error with nothing in square brackets after it was either reported part way through a plan update, before its status was known, or came from an update that stopped before carrying anything out.
