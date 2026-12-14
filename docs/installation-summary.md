# Installation summary

Please see the sections below for how to achieve each step. This is just a checklist of things:

1. Before you start, it is recommended that you watch the [step-by-step installation](video-guides.md#basic-installation) videos,
see the [video guides](video-guides.md) section for those and other videos
2. Make sure the right [inverter control module](install.md#inverter-control-install) is installed and running
3. Install a file editor (either the File editor or Studio Code Server app) to enable you to edit configuration files if you haven't already - [Editing configuration files](install.md#editing-configuration-files-in-home-assistant)
4. Install - [Predbat app install](install.md#predbat-app-install) for HAOS, or as a [Docker install](install.md#docker-install)
5. Decide on and setup a Solar Forecast. It's recommended that you use [Solcast](install.md#solcast-home-assistant-integration-method), or you can use [Open-Meteo](install.md#predbat-direct-to-open-meteo) (free, no API key required) or [Forecast.solar](install.md#predbat-direct-to-forecastsolar).<BR>For Solcast:
    - Register for a Solcast hobbyist account if you haven't already [Solcast install](install.md#solar-forecast-install) and either:
    - [Configure Predbat to call Solcast](install.md#predbat-direct-solcast-method) for the Solar forecast, or
    - [Install and configure the Solcast integration](install.md#solcast-home-assistant-integration-method), and check that you see the Solcast data in Home Assistant
6. Follow the [Energy Rates](energy-rates.md) instructions to tell Predbat what your import and export energy rates are.
If you use Octopus Energy then this includes installing the Octopus Energy integration (if you haven't already) - [Octopus Energy](energy-rates.md#octopus-energy-home-assistant-integration)
7. Edit Predbat's `apps.yaml` configuration file to match your system - [apps.yaml settings](apps-yaml.md)<BR>
The apps.yaml file will be in either the directory `/app_configs/6adb4f0d_predbat` or `/config/appdaemon/apps/batpred/config/` depending on which Predbat install method you used.
    - Inverter settings match the names in GivTCP - should be automatic (but if you have 2 names you will have to edit apps.yaml)
        - You have set the right number of inverters (**num_inverters**)
        - Adjust your **inverter_limit** and **export_limit** as required
    - You have your [energy rates](energy-rates.md) set correctly either using Octopus Energy integration or entered manually
    - That the Solcast integration (if being used) is matching the configuration correctly - should be automatic
    - If you have an electric car you have set up the [Car Charging](car-charging.md) configuration
8. Start Predbat planning:
    - Check that there are no [errors in apps.yaml](web-interface.md#apps-view)
    - Comment out or delete the ['template: True' line in apps.yaml](apps-yaml.md#basics). Until you do, Predbat does not produce a plan and **predbat.status** shows 'Error: Template Configuration'
    - Start with **select.predbat_mode** set to 'Monitor' but remember to change it later to enable Predbat to control your inverter
9. Add the Predbat entities to your dashboard - [Output data](output-data.md)
10. Follow the [Configuration Guide](configuration-guide.md) to set 'standard' Predbat configuration settings depending on your import and export tariffs
11. The detailed [Customisation Guide](customisation.md) lists all Predbat's controls and settings in Home Assistant that can be tuned for your system
12. Set up the Predbat Plan card so you can check what Predbat is planning to do - [Create the Predbat Plan card](predbat-plan-card.md)
13. Set up the Apex Charts for other views on what Predbat is doing - [Creating the charts](creating-charts.md)
14. Then check that Predbat is working correctly:
    - Look at the [Predbat log file](output-data.md#predbat-logfile) and make sure you have no errors or warnings that are unexpected
    - The **predbat.status** in Home Assistant should show what Predbat is doing, for example 'Demand' when the battery is simply meeting the house load (if there are any errors then they are reported here too)
15. Look at the [FAQ](faq.md) for help

Overview of the key configuration elements:

![image](https://github.com/springfall2008/batpred/assets/48591903/7c9350e0-2b6d-49aa-8f61-93d0547ae6d0)
