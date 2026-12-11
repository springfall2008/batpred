# Inverter setup

PredBat was originally written for GivEnergy inverters using the GivTCP integration but has now been extended to [many inverter models](#inverter-configurations).

Follow the [Predbat installation guide](install.md) for full instructions to setup and configure Predbat. This document covers only the steps that are specific to different inverter types.

To setup the inverter with Predbat you will need to:

1. Install the appropriate Home Assistant integration for your inverter

2. Configure the integration according to its documentation

3. Confirm that the integration is working.  Are you receiving data from the various sensors (grid energy, charge limit, solar PV generated, etc)?<BR>
   Can you control the inverter using its Home Assistant controls?

4. For most inverters there is a custom `apps.yaml` template configuration file that must be used in place of the GivTCP template file installed by default with Predbat:

   - Open the inverter-specific template file with a browser
   - Using a [file editor in Home Assistant](install.md#editing-configuration-files-in-home-assistant), edit the default `apps.yaml` configuration file
   - Select-all in the default `apps.yaml`, and delete the entire template contents
   - Select-all in the inverter-specific template file opened earlier, and copy and paste the contents into the Home Assistant file editor - if
     you copy but don't replace the standard `apps.yaml` template then Predbat will not function correctly.

5. Follow the inverter-specific setup steps detailed below for each inverter (click on the inverter name in the table).<BR>
   Steps vary for each inverter, for some there are no additional steps, but for other inverters there are additional controls, scripts and automations that have to be created for Predbat to work with that inverter type.

6. Follow the rest of the [Predbat install instructions](install.md), in particular review that `apps.yaml` is configured correctly for your inverter.

## Inverter Configurations

The table below lists the inverters and required Home Assistant integrations that have had Predbat configurations developed.

Additionally, if your inverter type is not listed, you can create a [custom inverter definition for Predbat](#i-want-to-add-an-unsupported-inverter-to-predbat).
Once you get everything working please share the configuration as a GitHub issue so it can be incorporated into the Predbat documentation.

   | Name | Integration | Template |
   | :---------------------------- | :------------- | :------------ |
   | [GivEnergy with GivTCP](#givenergy-with-givtcp) | [GivTCP](https://github.com/britkat1980/ha-addons) | [givenergy_givtcp.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_givtcp.yaml) |
   | [Givenergy with GE Cloud](#givenergy-with-ge-cloud) | Predbat | [givenergy_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_cloud.yaml) |
   | [Givenergy with GE Cloud EMS](#givenergy-with-ge-cloud-ems) | Predbat | [givenergy_ems.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_ems.yaml) |
   | [Givenergy EMS with GE Local](#givenergy-ems-with-ge-local) | [GE Local](https://github.com/dewet22/givenergy-hass) | [givenergy_local_ems.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_local_ems.yaml) |
   | [Givenergy/Octopus No Home Assistant](#givenergy-octopus-cloud-direct-no-home-assistant) | n/a | [ge_cloud_octopus_standalone.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ge_cloud_octopus_standalone.yaml) |
   | [AlphaESS Cloud](#alphaess-cloud) | Predbat | [alphaess_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/alphaess_cloud.yaml) |
   | [Anker SOLIX X1](#anker-solix-x1) | [anker-x1-ha](https://github.com/afewyards/anker-x1-ha) | [anker_x1.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/anker_x1.yaml) |
   | [Canadian Solar EP Cube](#canadian-solar-ep-cube) | [ha-ep-cube](https://github.com/SkiLtY/ha-ep-cube) | [ep_cube_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ep_cube_cloud.yaml) |
   | [DEYE Cloud](#deye-cloud) | Predbat | See [apps.yaml](apps-yaml.md#deye-cloud-api) |
   | [Enphase Cloud](#enphase-cloud) | Predbat | [enphase_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/enphase_cloud.yaml) |
   | [Fox](#fox) | [Foxess](https://github.com/nathanmarlor/foxess_modbus/) | [fox.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/fox.yaml) |
   | [Fox Cloud](#fox-cloud) | Predbat | [fox_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/fox_cloud.yaml) |
   | [Fronius GEN24](#fronius-gen24) | [Fronius](https://www.home-assistant.io/integrations/fronius/) + [fronius-modbus-control](https://github.com/knackerbrot/fronius-modbus-control) | [fronius.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/fronius.yaml) |
   | [GoodWe](#goodwe) | [GoodWe Inverter](https://github.com/mletenay/home-assistant-goodwe-inverter) | [goodwe.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/goodwe.yaml) |
   | [Growatt Cloud OpenAPI](#growatt-cloud-openapi) | Predbat built-in | Configured by Predbat.com OAuth setup |
   | [Growatt with Solar Assistant](#growatt-with-solar-assistant) | [Solar Assistant](https://solar-assistant.io/help/home-assistant/setup) | [spa.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solar_assistant_growatt_spa.yaml) or [sph.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solar_assistant_growatt_sph.yaml) |
   | [Hanchu ESS Cloud](#hanchu-ess-cloud) | Predbat | [hanchu.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/hanchu.yaml) |
   | [Huawei](#huawei) | [Huawei Solar](https://github.com/wlcrs/huawei_solar) | [huawei.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/huawei.yaml) |
   | [Indevolt Battery](#indevolt-battery) | [Indevolt](https://www.home-assistant.io/integrations/indevolt/) | [indevolt.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/indevolt.yaml) |
   | [Kostal Plenticore](#kostal-plenticore) | [Kostal Plenticore](https://www.home-assistant.io/integrations/kostal_plenticore) | [kostal.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/kostal.yaml) |
   | [LuxPower](#luxpower) | [LuxPython](https://github.com/guybw/LuxPython_DEV) | [luxpower.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/luxpower.yaml) |
   | [SigEnergy](#sigenergy-sigenstor) | [SigEnergy](https://github.com/TypQxQ/Sigenergy-Local-Modbus) | [sigenergy_sigenstor.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_sigenstor.yaml) |
   | [SigEnergy Cloud](#sigenergy-cloud) | Predbat built-in | [sigenergy_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_cloud.yaml) |
   | [Sofar inverters](#sofar-inverters) | [Sofar MQTT integration](https://github.com/cmcgerty/Sofar2mqtt) | [sofar.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar.yaml) |
   | [Sofar HYD with Solarman Modbus](#sofar-hyd-with-solarman-modbus) | [Solarman](https://github.com/davidrapan/ha-solarman) | [sofar_modbus.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar_modbus.yaml) |
   | [SolarEdge inverters](#solaredge-inverters) | [Solaredge Modbus Multi](https://github.com/WillCodeForCats/solaredge-modbus-multi) | [solaredge.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solaredge.yaml) |
   | [Solax Cloud](#solax-cloud) | Predbat | [solax_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solax_cloud.yaml) |
   | [Solax Gen2 inverters](#solax-gen2-inverters) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [solax_gen2.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_gen2.yaml) |
   | [Solax Gen4 inverters](#solax-gen4-inverters) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus)<BR>in Modbus Power Control Mode | [solax_sx4.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_sx4.yaml) |
   | [Solis Cloud](#solis-cloud) | Predbat | [solis_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solis_cloud.yaml) |
   | [Solis Hybrid inverters (Firmware before FB00)](#solis-inverters-before-fb00) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [ginlong_solis.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ginlong_solis.yaml) |
   | [Solis Hybrid inverters (Firmware FB00 and later)](#solis-inverters-fb00-or-later) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [ginlong_solis_fb00.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ginlong_solis_fb00.yaml) |
   | [Solis Local](#solis-local) | [Pho3niX90's Modbus integration](https://github.com/Pho3niX90/solis_modbus) | [solis_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solis_local.yaml) |
   | [Sungrow SH inverters](#sungrow-sh-inverters) | [Sungrow SHx Modbus](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant) | [sungrow_sh.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sungrow_sh.yaml) |
   | [Sunsynk Cloud](#sunsynk-cloud) | Predbat | See [apps.yaml](apps-yaml.md#sunsynk-cloud-api) |
   | [SunSynk](#sunsynk) | [Sunsynk](https://github.com/kellerza/sunsynk) | [sunsynk.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sunsynk.yaml) |
   | [Tesla Powerwall](#tesla-powerwall) | [Tesla Fleet](https://www.home-assistant.io/integrations/tesla_fleet) or [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) | [tesla_powerwall.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/tesla_powerwall.yaml) |
   | [Tesla Powerwall via Teslemetry component (beta)](#teslemetry-component-beta) | Predbat built-in | [teslemetry.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry.yaml) |
   | [Tesla Powerwall via Teslemetry local control](#teslemetry-local-control) | [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) paired with the local Powerwall gateway | [teslemetry_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry_local.yaml) |
   | [Victron](#victron) | [Victron GX](https://www.home-assistant.io/integrations/victron_gx/) | [victron.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/victron.yaml) |

Note that support for all these inverters is in various stages of development. Please expect things to fail and report them as Issues on GitHub.

## GivEnergy with GivTCP

It's recommended that you first watch the [Installing GivTCP and Mosquitto Apps video from Speak to the Geek](https://www.youtube.com/watch?v=d06Mqeplvns).

1. Install Mosquitto Broker app:

- Go to Settings / Apps / Install app (bottom right)
- Scroll down the apps list, to find 'Mosquitto broker', click on the app, then click 'INSTALL'
- Once the Mosquitto broker has been installed, ensure that the 'Start on boot' and 'Watchdog' options are turned on, and click 'START' to start the app
- Next, configure Mosquitto broker by going to Settings / Devices and Services / Integrations.
  Mosquitto broker should appear as a Discovered integration so click the blue 'CONFIGURE' button, then SUBMIT to complete configuring Mosquitto broker

2. Install the GivTCP app:

- Go to Settings / Apps / Install app
- Click the three dots in the top right corner, then Repositories

- You'll need to add the GivTCP repository as an additional custom repository so paste/type
'[https://github.com/britkat1980/ha-addons](https://github.com/britkat1980/ha-addons')' into the text box and click 'Add' then 'Close'<BR>
NB: this URL is for GivTCP v3, not v2 as covered in the video.
- Click the back button and then re-navigate to Settings / Apps / Install app so Home Assistant picks up the GivTCP app from the custom repository
- Scroll down the app list, to find 'GivTCP-V3', you should see the three apps; the production version, the latest beta and the latest dev versions.
Click on the 'GivTCP' app, then click 'INSTALL'
- Once GivTCP has been installed, ensure that the 'Start on boot' and 'Watchdog' options are turned on

3. Configure GivTCP:

- All configuration for GivTCP is done via the app Web interface
- On the GivTCP app, click 'START' to start the app
- Once the app has started, click 'Open Web UI' or go to [http://homeassistant.local:8099/](http://homeassistant.local:8099/), then click 'Go to Config Page' to configure GivTCP
- GivTCP will auto-discover your inverters and batteries so you shouldn't need to manually enter these, but check the IP address(s) it finds are correct

- If you have a single AIO then for Predbat to be able to communicate via REST to the AIO, it MUST be the first device configured in GivTCP.  Conversely if you have a gateway and multiple AIO's then the gateway MUST be the first device in GivTCP

- If you have multiple inverters you may wish to change the default device prefixes that GivTCP assigns ('givtcp', 'givtcp2', 'givtcp3', etc)
  to make it easier to identify your devices within Home Assistant.<BR>
  For example, if you have a gateway and two AIOs you could use the prefixes 'GW', 'AIO-1' and 'AIO-2'.
  The prefixes should be set before you start using GivTCP in anger
  as changing the prefixes later on will result in both the old and new sensor names appearing in Home Assistant with the 'old' sensors being "unavailable".<BR>
  Note that if you do change the givtcp prefixes then you will also have to edit the `apps.yaml` configuration file to match,
  and change the sensor names that Predbat is looking for (by default prefixed 'givtcp_xxx') to your new sensor naming structure

- Click Next and Next to get to the Selfrun page, and turn on Self Run so that GivTCP automatically retrieves data from your inverter. The Self Run Loop Timer is how often GivTCP will retrieve data - it's
  recommended that set this to a value between 20 and 60, but not less than 15 seconds as otherwise the inverter will then spend all its time talking to GivTCP
  and won't communicate with the GivEnergy portal and app

- GivTCP auto-populates the MQTT page so as long as you're using Mosquitto broker within Home Assistant;
  you won't need to create a dedicated MQTT user or enter the details on the MQTT page

- You don't need to configure the Influx page. Tariff and Palm pages can also be skipped as these functions are done by Predbat

- (Optional) On the Web page, you can turn the Dashboard on to see a simple power flow diagram for your inverters (similar to the GivEnergy mobile app)

- On the 'Misc' page check that 'Print Raw' is set to on for added monitoring

- Finally, click 'Save and Restart' and GivTCP should start communicating with your inverters
  and will automatically create a set of 'givtcp_xxx' entities in Home Assistant for your inverter data, inverter controls and battery data

- Check the GivTCP Log tab that there aren't any errors; it should end with 'Publishing Home Assistant Discovery messages'

4. Before you start using GivTCP to control your inverter

Verify in the GivEnergy portal settings the following inverter settings are set correctly as these are settings that Predbat doesn't control, and if not set correctly could affect your battery activity:

- "Inverter Charge Power Percentage" is set to 100 (Predbat has its own low-rate charge control you can use if you wish)

- "Inverter Discharge Power Percentage" is set to 100. If you do wish to set a lower discharge rate then its recommended that instead you set [inverter_limit_discharge in apps.yaml](apps-yaml.md#inverter-control-configurations) to the rate

- "Battery Cutoff % Limit" is set to 4

- "Enable AC Charge Upper Limit' is enabled (if you have this option)

- That charge slot 2 (or more) are disabled (as Predbat only uses slot1)

- That discharge slot 2 (or more) are disabled  (as Predbat only uses slot1)

5. Specific Predbat configuration requirements for certain GivEnergy equipment

The rest of the [Predbat installation instructions](install.md) should now be followed,
but its worth highlighting that there are a few specific settings that should be set for certain GivEnergy equipment.
These settings are documented in the appropriate place in the documentation, but for ease of identification, are repeated here:

- If you have a single AIO then control is directly to the AIO, so make sure [givtcp_rest](apps-yaml.md#rest-interface-inverter-control) lists the AIO's own GivTCP endpoint
- If you have multiple AIOs then all control of the AIOs is done through the Gateway; Predbat works this out from what GivTCP reports and configures them as one inverter
- If you configure the GivTCP entities in `apps.yaml` yourself (`givtcp_automatic: false`), see [geserial in apps.yaml](apps-yaml.md#geserial) for AIO, Gateway and 3-phase setups
- If you have multiple AIOs you might want to consider setting [inverter charge and discharge limits](apps-yaml.md#inverter-control-configurations)
  unless you want to charge and discharge at the full 12kWh!
- Predbat scales the battery size by the state of health and depth of discharge GivTCP reports. If the size it shows is still wrong (2.6kWh, 5.2kWh and AIO batteries
  can be reported incorrectly to GivTCP) then set [battery_scaling in apps.yaml](apps-yaml.md#battery-size-scaling), which takes priority
- Predbat only uses the battery pause controls your inverter reports through GivTCP. If you configure the inverter yourself (`givtcp_automatic: false`) and have an older inverter
  (AC3 or Gen 1 hybrid) with firmware that has battery pause support you may need to [comment out pause start and end time controls in apps.yaml](apps-yaml.md#schedule)
- If you have a Gen 2, Gen 3 or AIO then you may need to set [inverter_reserve_max in apps.yaml](apps-yaml.md#inverter-reserve-maximum) to 98.
  If you have a Gen 1 or a firmware version that allows the reserve being set to 100 then you can change the default from 98 to 100
- If your inverter has been wired as an EPS (Emergency Power Supply) or AIO 'whole home backup', consider setting
  [input_number.predbat_set_reserve_min](customisation.md#inverter-control-options) to reserve some battery power for use in emergencies.

**NB: GivTCP and Predbat do not currently yet work together for 3-phase inverters**.
This is being worked on by the author of GivTCP, e.g. see [GivTCP issue: unable to charge or discharge 3 phase inverters with Predbat](https://github.com/britkat1980/giv_tcp/issues/218)

## GivEnergy with GE Cloud

- Firstly [create a GivEnergy API key](apps-yaml.md#givenergy-cloud-data) so that Predbat can control your inverters
- Now copy the template `givenergy_cloud.yaml` from templates over the top of your `apps.yaml` and edit
    - Set **ge_cloud_key** to your API key (ideally as `!secret ge_cloud_key`, see [Storing secrets](apps-yaml.md#storing-secrets))
- The template sets **ge_cloud_automatic** to `true`, so Predbat finds your inverters and batteries in the GE Cloud and configures itself to use the appropriate GE Cloud controls; you don't need to set serial numbers or controls in `apps.yaml`, and any inverter and battery controls you add there are ignored
- Predbat talks to GE Cloud itself, so no GivEnergy Home Assistant integration is needed.
  If you set Predbat up with an older copy of this template, which pointed at the `sensor.ge_inverter_...` entities of the old `ge_cloud` Home Assistant integration, replace your `apps.yaml` with the new template and then remove that integration
- Make sure that the 'discharge down to' registers are set to 4% and charge and discharge slots 2, 3 and 4 are disabled in the portal by setting the start and end times to 00:00 (if you have them).
- Predbat does not use Freeze Export on GivEnergy 3-phase inverters, whether controlled through GE Cloud or through the Predbat hub.
  On the 3-phase hybrid there is no battery pause setting and the charge rate only limits charging from the grid, so solar carries on charging the battery during a Freeze Export slot.
  The AC-coupled 3-phase model is treated the same way as a precaution; it has not been checked and may in fact be able to hold.
  Predbat detects these inverters, logs that Freeze Export is not supported and stops planning it; forced export is not affected.
  If any inverter in a multi-inverter system does not support Freeze Export then it is turned off for all of them.
- If you have set **ge_cloud_automatic** to `true` and the GE Cloud does not return accurate **load_today** energy information, you can [override the GE Cloud load data](apps-yaml.md) by creating a custom template sensor and setting **ge_cloud_load_today_ignore** to true in `apps.yaml`.
- The charge/export slot start and end times are stored by GivEnergy in the timezone set on your GivEnergy account. Predbat reads this timezone from the GivEnergy account details and translates the slot times into
  the Predbat **timezone** setting, so the times shown on the Predbat select entities may differ from those shown in the GivEnergy portal if the two timezones do not match.

## GivEnergy with GE Cloud EMS

- First, [create a GivEnergy API key](apps-yaml.md#givenergy-cloud-data) so that Predbat can control your inverters
- Now copy the template `givenergy_ems.yaml` from templates over the top of your `apps.yaml` and edit
    - Set **ge_cloud_key** to your API key (ideally as `!secret ge_cloud_key`, see [Storing secrets](apps-yaml.md#storing-secrets))
    - The template already sets **ge_cloud_direct** and **ge_cloud_automatic** to `true`, so no inverter serial numbers are needed: Predbat finds the EMS and its inverters itself
- Predbat will auto-configure itself to use the appropriate GE Cloud controls for the EMS and if you add extra inverter and battery controls to `apps.yaml`, these will be ignored
- As Predbat will only use slot 1, turn off charge, export and discharge slots 2, 3 and 4  - set the start and end times for these to 00:00
- On each battery inverter, leave its own charge slot 1 and DC discharge slot 1 set to 00:00-23:59 so that they never override a command from the EMS. Predbat re-reads these windows every 12 hours, with its other control settings; if it finds a slot 1 window set to anything else it warns in the log and in the Predbat status, and, while it is in control and not read only, puts the window back to 00:00-23:59. A change made in the GivEnergy portal can therefore stand for up to 12 hours before Predbat notices it.
- Predbat keeps the EMS's own discharge slot 1 at 00:00-23:59 too (re-reading it every 12 hours and putting it back if it has changed), and does not use it as an idle window. It controls the plant through the EMS:
    - the charge slot 1 window and its **Charge SOC % Limit 1** (the charge target),
    - the export slot 1 window and its **Export SOC Limit 1** (the export target: the EMS exports down to it, then carries on as normal),
    - the discharge slot 1 **Discharge SOC Limit 1** as the reserve (in eco the EMS does not discharge below it).
- On the battery inverters Predbat writes only the charge and discharge rates, to modulate power. It holds each one's eco off and its AC charge upper limit at 100% with the limit switched off, keeps any charge or discharge rate percentage, charge up to % and maximum output % at 100% so they cannot cap the rates it writes, and never writes their reserve or lower limits, slots 2-10, AC charge switch or real-time control.
- Predbat works out **load_today** for an EMS from its grid, solar and battery counters by energy balance, rather than from the EMS's own consumption counter, which counts battery charging from the grid as house load - see [EMS house load](components.md#ems-house-load-gecloud). If you would still rather use your own sensor, you can [override the GE Cloud load data](apps-yaml.md) by creating a custom template sensor and setting **ge_cloud_load_today_ignore** to `true` in `apps.yaml`.

## GivEnergy EMS with GE Local

[GE Local](https://github.com/dewet22/givenergy-hass) (`givenergy_local`) is a Home Assistant integration that talks to the GivEnergy EMS and its inverters directly over Modbus TCP on your network, with no GivTCP, MQTT broker or GivEnergy cloud involved.
Users running an EMS with two AC-coupled inverters have found it more reliable than GivTCP for local EMS control, and it provides the house load energy and power sensors that previously had to be built by hand with integral and utility meter helpers.

Predbat uses its built-in GivEnergy EMS inverter type (`GEE`) and controls the plant through the EMS charge and export slot 1. The EMS reports battery power, PV, load and grid for the whole plant, while battery SoC, size, reserve and charge/discharge rate come from each inverter.
Thanks @njhcarroll for this configuration, and @andrewmusty and @markbw999 for the earlier GivTCP work on EMS local control.

- Install GE Local version 1.3.34 or later from the [Marketplace](install.md#hacs-and-the-marketplace) (or from HACS on Home Assistant 2026.10 or older), and configure it for your EMS
- Confirm that the EMS and both inverters show their sensors, and the EMS shows its charge and export slot controls
- Copy the template [givenergy_local_ems.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_local_ems.yaml) over your `apps.yaml`. The template is for an EMS with two inverters; for a single inverter set `num_inverters: 1` and delete the second entry of every list
- At the top of `apps.yaml`, set:
    - **ems_serial**, **inv1_serial** and **inv2_serial** to your EMS and inverter serial numbers, in lower case as they appear in the GE Local entity names. It doesn't matter which inverter is 1 and which is 2
    - **area** to the Home Assistant area your GivEnergy devices are in, as Home Assistant includes the area at the start of the entity names (e.g. `sensor.garage_givenergy_...`). If your devices have no area, remove `{area}_` from every entity name
- Check that every entity in `apps.yaml` exists in Developer Tools / States. GE Local can also write out a starting `apps.yaml` with the correct entity names for your install: in Home Assistant go to **Developer Tools → Actions** and run **GivEnergy Local: Generate Predbat Config**
- Set **inverter_limit** to each inverter's AC rating, e.g. 3000 for a 3 kW AC-coupled inverter
- Delete the `template: True` line and restart Predbat

The individual inverters must be set up so that they never override a command from the EMS:

- On each inverter set AC charge slot 1 and DC discharge slot 1 to 00:00-23:59
- On each inverter set the battery charge and discharge rates to their maximum (e.g. 3000 W), so that Predbat's charge and discharge rate percentages work as expected
- Predbat only uses EMS charge slot 1 and export slot 1, so turn EMS charge and export slots 2, 3 and 4 off by setting their start and end times to 00:00

Notes:

- The EMS balances the inverters itself, so leave Predbat's inverter balancing off: **switch.predbat_balance_inverters_enable** is off by default, don't turn it on
- GE Local's house load (**load_today** / **load_power**) is worked out from the EMS power readings, so it only has data from the day you installed the integration. Wait a day or two before relying on Predbat's plan
- The `GEE` inverter type also sets an EMS discharge slot for Eco mode. If Predbat's log warns that it is unable to read the idle start/end time, uncomment **idle_start_time** and **idle_end_time** in the template and point them at the EMS discharge slot 1 start and end entities
- If a battery reports more capacity than it can use (e.g. an older battery with 80% depth of discharge), set its **battery_scaling** entry to 0.8
- GE Local's generated config leaves **reserve** and the charge and discharge rates out, as the EMS controller itself has no register for them. The template sets them on each inverter instead, which is how they have been tested
- If you are moving from GivTCP, GE Local's documentation describes a script to migrate your long-term statistics
- Report problems with the GE Local entities on the [GE Local GitHub](https://github.com/dewet22/givenergy-hass/issues), and problems with Predbat's control of the EMS as a Predbat issue

## GivEnergy Octopus Cloud Direct - No Home Assistant

- Take the template and enter your GivEnergy API key directly into `apps.yaml`
- Set your Octopus API key in `apps.yaml`
- Set your Solcast API key in `apps.yaml`
- Review any other configuration settings

Launch Predbat with hass.py (from the Predbat-addon repository) either via a Docker or just on a Linux/MAC/WSL command line shell.

## AlphaESS Cloud

**Experimental**

Predbat has a built-in AlphaESS Cloud integration for AlphaESS hybrid inverters via the AlphaESS Open API, providing monitoring and timed charge control - no local Modbus/RS485 Home Assistant integration is required.

**It cannot control export.** The AlphaESS Open API has no forced-export, working-mode or dispatch endpoint, and its discharge window turns out to be a *permission* window rather than a forced export, so neither Force Export nor Freeze Export reaches the grid - see [AlphaESS cannot be used to control export](apps-yaml.md#alphaess-cannot-be-used-to-control-export) for the detail and for why you should set `select.predbat_mode` to `Control charge` on these systems. Forced export is available on the hardware over local Modbus, just not over the cloud API.

Nobody on the Predbat project has AlphaESS hardware, so this integration's wire behaviour is inferred from AlphaESS's published Open API documentation and the Home Assistant AlphaESS integration rather than confirmed against real inverters - every request and response is traced to the log by default so you can capture evidence for an issue report. A standalone diagnostics CLI (`apps/predbat/alphaess.py`) is included specifically so you can verify it against your own system, using the [diagnostics CLI](#verifying-with-the-alphaess-diagnostics-cli) below, before trusting Predbat with control.

### Verifying with the AlphaESS diagnostics CLI

Before turning on control, run the standalone CLI from the `apps/predbat` directory to confirm your AppID/AppSecret work and that the readings match the AlphaESS app:

```bash
cd apps/predbat
python3 alphaess.py --app-id YOUR_APP_ID --app-secret YOUR_APP_SECRET
```

This is read-only: it discovers every battery system on the account, polls each one's config and telemetry once, and prints what it found - it never writes anything. Useful flags for narrowing it down:

- `--serial <sn>` - restrict to one system instead of every system on the account
- `--dump-settings` - also print the full charge/discharge config object for each system, useful for confirming the current schedule against the app
- `--api-delay <seconds>` - override the default 2-second pacing between API calls

For each system, the output ends with a `Derived:` line (the capacity/inverter_limit/battery_rate_max Predbat computed) and a `Telemetry source:` line that tells you two things worth checking before you rely on the system:

- Whether it's on `live (getLastPowerData)` or has fallen back to `history (getOneDayPowerBySn, 5 minute)` - the second is expected for some models and Predbat re-probes for live data automatically, but it's worth knowing which one you're on
- Whether the periodic schedule API is entitled (`yes`, `no (6017)` or `unknown`) - entitled systems get up to six windows and a real power setpoint; everyone else uses the older two-window endpoints, which have no rate field at all

Check the dumped `soc`, `battery_power`, `grid_power`, `load_power` and `pv_power` readings against the AlphaESS app, and in particular note the sign of `battery_power` while charging versus discharging - this convention is inferred from the API docs rather than confirmed on real hardware, and getting it wrong would invert Predbat's whole model of the battery. Please report your findings via a GitHub issue so the assumption can be confirmed or corrected.

#### Binding and unbinding a system

Binding and unbinding are account-management actions, separate from the read-only run above, and every one of them prompts `Send the ... request? [y/N]` before doing anything - answer anything other than `y` (or run with stdin closed, e.g. under `cron` or CI) and nothing is sent.

To bind a new system to your AppID, first trigger AlphaESS to email a verification code to the system's registered owner:

```bash
python3 alphaess.py --app-id YOUR_APP_ID --app-secret YOUR_APP_SECRET --verify --serial AL70110230306xx --check-code YOUR_CHECK_CODE
```

`--check-code` is the system's CheckCode, found on the device label or from your installer - it is not the emailed verification code. Once the email arrives, complete the bind with the code from it:

```bash
python3 alphaess.py --app-id YOUR_APP_ID --app-secret YOUR_APP_SECRET --bind --serial AL70110230306xx --code CODE_FROM_EMAIL
```

To unbind a system from your AppID:

```bash
python3 alphaess.py --app-id YOUR_APP_ID --app-secret YOUR_APP_SECRET --unbind --serial AL70110230306xx
```

**`--unbind` is one-way from Home Assistant/the CLI.** Once unbound, Predbat can no longer read or control that system, and there is no `--bind`-from-nothing shortcut back - re-binding needs a fresh verification code emailed to the owner, via `--verify` then `--bind` as above, or via the AlphaESS portal.

See [AlphaESS Cloud API](apps-yaml.md#alphaess-cloud-api) in `apps.yaml` for the full list of `alphaess_*` settings, defaults and important behaviour to be aware of - including the export-control limitation above, and the write-timing, freeze-signalling, `export_limit` and `battery_rate_max` notes that apply to every AlphaESS install.

## Anker SOLIX X1

The Anker SOLIX X1 hybrid inverter has no native Predbat integration. It is read and controlled locally over Modbus TCP by the [anker-x1-ha](https://github.com/afewyards/anker-x1-ha) integration, and Predbat drives it through its generic [Service API](#service-api).

Over Modbus the X1 has no charge schedule, target SoC or reserve controls. What it does have is a signed battery power setpoint (negative to charge, positive to discharge) that it follows in VPP work mode. All of Predbat's service hooks call one Home Assistant script, `script.predbat_anker_x1_control`, which puts the X1 into VPP mode and writes that setpoint, and hands the battery back to the X1's own Self-consumption mode when Predbat isn't charging or exporting. Predbat watches the battery SoC and stops a charge or export itself when the target is reached, except at a 100% charge target, where it keeps charging and leaves the battery to stop accepting charge when full.

Copy the template [anker_x1.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/anker_x1.yaml) over your `apps.yaml`, install the Home Assistant package [anker_x1_package.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/anker_x1_package.yaml), and follow the steps below.

### Anker SOLIX X1 Prerequisites

- Install the [anker-x1-ha](https://github.com/afewyards/anker-x1-ha) integration (it isn't in the default catalogue: on Home Assistant 2026.11 or newer use **Add from link** in the [Marketplace](install.md#hacs-and-the-marketplace), or on 2026.10 or older add it to HACS as a custom repository) and configure it with your X1's IP address. **Version 0.7.0 or later is required**: earlier versions took the setpoint's range from the X1's live limits, which collapse to almost nothing in VPP mode after a hold and can cap a charge to a few watts.
- Confirm the integration's "Anker X1" device shows battery SoC, battery power, PV power and the external meter's power (`sensor.anker_x1_meter_total_power`), and that `number.anker_x1_battery_setpoint_charge_discharge` and `switch.anker_x1_modbus_control_hand_battery_to_ha_vpp` exist.
- Make sure Home Assistant packages are enabled. `configuration.yaml` needs:

```yaml
homeassistant:
  packages: !include_dir_named packages
```

### Anker Step 1 — Install the Home Assistant package

Save [anker_x1_package.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/anker_x1_package.yaml) as `<config>/packages/anker_x1_package.yaml` and restart Home Assistant. It creates:

| Entity | Used for |
| ------ | -------- |
| `script.predbat_anker_x1_control` | Every `*_service` entry in `apps.yaml` |
| `input_number.predbat_anker_x1_charge_rate` | `charge_rate` |
| `input_number.predbat_anker_x1_discharge_rate` | `discharge_rate` |
| `sensor.anker_x1_house_load_today` | `load_today` |
| `sensor.anker_x1_house_load_power` | `load_power` |
| `sensor.anker_x1_battery_soc_for_predbat` | `soc_percent` |
| `automation.predbat_anker_x1_follow_the_charge_limit_near_full` | Lowers a charge near 100% (see the notes) |
| `input_text.predbat_anker_x1_last_command`, `input_number.predbat_anker_x1_setpoint_written`, `sensor.anker_x1_house_load_today_raw` | Internal to the package |

The package uses the entity IDs the integration creates for its "Anker X1" device. If yours differ, replace them throughout the package and `apps.yaml`. If your inverter is not 5 kW, change `battery_limit` in the script and the `max` of the two rate helpers.

### Anker Step 2 — Configure apps.yaml

- Set `soc_max` to your battery size in kWh: 5 per battery module
- Check `inverter_limit` and `battery_rate_max` against your inverter model (`sensor.anker_x1_model`). The template's 5000 is for the X1-H5K-S. Don't take the limit from `sensor.anker_x1_dischargeable_power`: that is the battery pack's DC capability (3300 W per module), not the inverter's AC output
- Set `reserve` and `battery_min_soc` to the minimum SoC set in the Anker app. The X1 has no reserve setting over Modbus, so Predbat's reserve is only used for planning and the X1 stops discharging at the app's minimum
- Delete the `template: True` line to allow Predbat to start
- Configure your energy rates - see [Energy Rates](energy-rates.md)

### Anker Step 3 — Test control before handing it to Predbat

With Predbat in read-only mode, run the script from Developer Tools → Actions:

```yaml
action: script.predbat_anker_x1_control
data:
  command: discharge
  power: 1000
```

The battery should ramp to about 1000 W of discharge within around ten seconds, and the X1's Work Mode should show VPP. Then run it with `command: auto` to hand control back: the Modbus Control switch turns off and the Work Mode returns to Self-consumption. Once that works, turn off read-only mode and let Predbat take control.

### Anker SOLIX X1 Notes

- **Skipping repeated writes:** the start and hold services use `repeat: True`, so Predbat re-sends them on every run and takes control back if the X1 drops out of VPP mode. Every setpoint write also rewrites the X1's work-mode register, so the script skips a write when the X1 is already doing what was asked.
- **Stopping:** turning Modbus Control off clears the setpoint but leaves the X1 in App-managed mode rather than Self-consumption, so the script sets the work mode explicitly afterwards.
- **Holds at the reserve:** Predbat sends `charge_freeze_service` whenever a charge window's target is the reserve, even with `support_charge_freeze: False`. Holding at 0 W at the bottom of the battery achieves nothing that Self-consumption doesn't, so the script treats a hold at or within 1% of the reserve as `auto`. A hold higher up still holds the battery at 0 W, which also stops it charging from solar during the hold.
- **Charging near full:** asked to charge harder than the battery will take, which happens above about 95%, the X1 overshoots into discharge for a few seconds at a time, at up to several kW. Predbat only updates every five minutes, so the package's automation keeps a running charge at 90% of the X1's live charge limit (`sensor.anker_x1_rechargeable_power`) from 95% up, never more than Predbat asked for.
- **Grid energy sensors:** anker-x1-ha 0.7.0 renamed "Grid Bought Today" / "Grid Fed-in Today" to "Grid Bought" / "Grid Fed-in". Older installs keep the `_today` entity IDs, and both the template and the package accept either name. These counters are lifetime totals on X1 firmware 1.0.19.16 and reset at midnight on 1.0.16.1. Predbat only uses how much they rise each day, so both work.
- **House load:** the X1 reports no house load energy, so the package works it out as PV + grid import + battery discharge - grid export - battery charge, from how far each counter moved every minute. Inverter conversion losses end up counted as house load.
- **Battery SoC filter:** the X1 occasionally reports an unavailable SoC or a momentary 0%. `sensor.anker_x1_battery_soc_for_predbat` holds the last good reading for up to 15 minutes so a single bad read doesn't make Predbat plan from an empty battery.
- **Measured behaviour:** on a 3-module (15 kWh) pack, a forced charge holds 5 kW from the reserve to 95% and a forced export holds about 4.8 kW from the battery. Usable capacity measured 5.2-5.3 kWh per module, and grid-to-battery efficiency about 93%, which matches Predbat's default `inverter_loss` and `battery_loss`.

## Canadian Solar EP Cube

The EP Cube has no local Modbus; the only published control interface is the vendor cloud REST API. The [ha-ep-cube](https://github.com/SkiLtY/ha-ep-cube) custom integration (in the default Marketplace/HACS catalogue, MIT-licensed) bridges this to a Predbat-shaped set of entities and services:

- Install from the [Marketplace](install.md#hacs-and-the-marketplace) (or HACS on Home Assistant 2026.10 or older) - search "Canadian Solar EP Cube", Install (Download in HACS), then restart Home Assistant. Configure the integration with your EP Cube cloud account email + password (captcha is handled automatically).
- Copy the template [ep_cube_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ep_cube_cloud.yaml) over your `apps.yaml`. No additional helpers or template sensors are needed - entity IDs are stable (no per-account devId substitution).
- Predbat calls six of the integration's services (`charge_start`, `charge_stop`, `discharge_start`, `discharge_stop`, `charge_freeze`, `discharge_freeze`), and the integration translates each rate + window into a TOU-schedule rewrite on the cube. The template also lists an `idle_service`, which Predbat does not use.
- Writes are idempotent (no cloud call if the requested state is already active) and budgeted to a low number of writes per day. The integration snapshots your normal mode + TOU schedule on the first override and auto-reverts at the slot end.
- Restart Predbat after saving `apps.yaml` and check its log to confirm it sees the `sensor.ep_cube_*` entities and successfully calls the `ep_cube.*` services.

## DEYE Cloud

**Experimental**

Predbat has a built-in DEYE Cloud integration for DEYE (Sunsynk-family) hybrid inverters via the DeyeCloud OpenAPI, providing monitoring and battery control - no local Modbus/RS485 Home Assistant integration is required.

### What you need (self-hosted Home Assistant add-on)

DeyeCloud authentication needs **two separate credential pairs** - it is easy to confuse them:

1. **Developer application** - an *App ID* and *App Secret* that identify the API integration itself. Create a developer app once at [developer.deyecloud.com/app](https://developer.deyecloud.com/app); these become `deye_app_id` and `deye_app_secret`. This is **not** your normal login.
2. **DeyeCloud account login** - the email/username and password you use in the Deye/Sunsynk mobile app. These become `deye_username` and `deye_password`, and are what scope the connection to *your* stations and inverters.

Both pairs are required together - the token endpoint authenticates the *application* and the *account* in one call, so neither pair works on its own. Your account password is stored in `apps.yaml` and sent SHA-256 hashed by Predbat (never in plain text over the wire).

Also set the **data centre** your DeyeCloud account is registered in - `eu`, `am` or `india` - via `deye_data_center`.

Add the following to `apps.yaml` (all four credentials plus the data centre are required; `deye_company_id` is only needed for installer/business accounts):

```yaml
  deye_app_id: !secret deye_app_id          # developer App ID (developer.deyecloud.com/app)
  deye_app_secret: !secret deye_app_secret  # developer App Secret
  deye_username: !secret deye_username      # your DeyeCloud account email/username
  deye_password: !secret deye_password      # your DeyeCloud account password
  deye_data_center: 'eu'                    # eu | am | india
  deye_automatic: True
```

### Predbat.com (SaaS)

None of the above credentials are needed - connect your DeyeCloud account through Predbat.com and the token is injected and refreshed by the platform (`deye_auth_method: 'oauth'`).

### Automatic configuration

Set `deye_automatic: True` to have Predbat discover every battery inverter on your DeyeCloud account and wire up all the sensor and schedule control entities automatically - no manual `apps.yaml` sensor configuration is required.

See the components documentation for details [Components - DEYE Cloud API](components.md#deye-cloud-api-deye)

## Enphase Cloud

**Experimental**

Predbat has a built-in Enphase Cloud integration that logs in to the Enphase Enlighten cloud (the same unofficial web endpoints used by the Enlighten app/web site) for monitoring and battery control of Enphase IQ Battery systems - no local Home Assistant integration is required.

**Important**: there is no official Enphase API with battery control, so this relies on the unofficial Enlighten web-app API which Enphase may change without notice. Accounts with multi-factor authentication (MFA) enabled are **not supported** - disable MFA on the Enphase account before use.

- Copy the [enphase_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/enphase_cloud.yaml) template over the top of the supplied `apps.yaml` and set `enphase_username` and `enphase_password` to your Enlighten account credentials.
- Set `enphase_automatic: True` to have Predbat wire up all the sensor and control entities automatically - no manual `apps.yaml` sensor configuration is required.
- Predbat controls the battery by writing Enphase schedules: charge windows become charge-from-grid (CFG) schedules, export windows become discharge-to-grid (DTG) schedules, and freeze-export windows use restrict-battery-discharge (RBD) schedules, with the reserve set through the battery profile. `automatic_config` requires the site to support both CFG and DTG and fails configuration otherwise. Writes are cached optimistically and corrected by the next periodic re-read if they didn't land.
- When the plan holds the battery (Freeze charging, Hold charging, Hold for car, Hold for iBoost) Predbat sets the reserve to the battery's current charge level rounded down, not 1% above it, so the battery is never asked to charge up to a reserve above its charge level - see [How Predbat holds a Powerwall](#how-predbat-holds-a-powerwall), which works the same way.

See the components documentation for details [Components - Enphase API](components.md#enphase-api-enphase)

## Fox

Thanks to the work of @PeterHaban, for this Predbat configuration for Fox ESS inverters which Peter has working with a ECS4100h7 and UK Octopus Cosy.  It runs off the work modes and charge/discharge rates.

- Copy the Fox template over the top of the supplied `apps.yaml`, and edit for your system.

- Create an input_number helper using the HA to hold the minimum battery soc level %, and set it to 10%:

```yaml
  name: Battery Min SoC
  Min value: 0
  Max value: 100
```

- Create a template sensor in `configuration.yaml` (or the equivalent template helper in the HA UI) to hold the SoC remaining percentage converted to kWh

```yaml
template:
  - sensor:
      - name: "FoxESS SoC kWh remaining"
        unit_of_measurement: "kWh"
        device_class: energy
        state_class: total
        state: >
          {{ ((float(states.sensor.foxess_battery_soc.state)/100) *float(states.sensor.foxess_bms_kwh_remaining.state)) }}
```

- Create a template sensor in `configuration.yaml` (or the equivalent template helper in the HA UI) to hold the net grid power, combining the separate FoxESS integration import and export power sensors

```yaml
template:
  - sensor:
      - name: "FoxESS Grid Power"
        unit_of_measurement: "kW"
        device_class: power
        state_class: measurement
        state: >
          {% set import_p = states('sensor.foxess_grid_consumption') | float(0) %}
          {% set export_p = states('sensor.foxess_feed_in') | float(0) %}
          {{ import_p - export_p }}
```

- For an AC-coupled FoxESS inverter you will need a method to measure Solar Generation power and energy today for Predbat to use. The author of this configuration used an ESPHome flashed Emporia Vue 2, or you can use a Shelly EM or similar energy monitor.
  Replace the **pv_today** and **pv_power** entries in `apps.yaml` with the appropriate sensor names.

## Fox Cloud

- Predbat now has a built-in Fox cloud integration. Today it requires a battery that supports the scheduler mode to function.

See the components documentation for details [Components - Fox cloud](components.md#fox-ess-api-fox)

## Fronius GEN24

The Fronius GEN24 does not expose a native REST or MQTT control API that Predbat can use directly. Instead, control is implemented via a bridge layer: Predbat signals mode changes by toggling `input_boolean` helpers, Home Assistant automations watch those helpers and call a Python script via `shell_command`, and the Python script writes the appropriate Modbus registers to the inverter over TCP.

Copy the template [fronius.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/fronius.yaml) over the top of your `apps.yaml` and modify it for your system.

### Prerequisites

- Install the [Fronius integration](https://www.home-assistant.io/integrations/fronius/) in Home Assistant and confirm that inverter and battery sensors are appearing.
- Download `fronius_battery_control.py` from [fronius-modbus-control](https://github.com/knackerbrot/fronius-modbus-control) and place it in your HA config directory (e.g. `/config/fronius_battery_control.py`). Follow the [Prerequisites](https://github.com/knackerbrot/fronius-modbus-control#prerequisites) and [Safety Warning](https://github.com/knackerbrot/fronius-modbus-control#%EF%B8%8F-safety-warning) sections in the fronius-modbus-control README to configure your inverter's Modbus settings before proceeding.

> **Warning:** This script writes directly to inverter Modbus registers. Read the
> [safety warnings](https://github.com/knackerbrot/fronius-modbus-control#safety) in the
> fronius-modbus-control README before proceeding.

### Step 1 — Create HA helpers

Create the following helpers in Home Assistant (Settings → Devices & Services → Helpers).

**Input booleans** (toggle type):

| Entity ID | Name |
| --- | --- |
| `input_boolean.predbat_charge_start` | Predbat Charge Start |
| `input_boolean.predbat_charge_freeze` | Predbat Charge Freeze |
| `input_boolean.predbat_discharge_start` | Predbat Discharge Start |
| `input_boolean.predbat_discharge_freeze` | Predbat Discharge Freeze |

**Input numbers** (number type, unit: W):

| Entity ID | Name | Min | Max | Step |
| --- | --- | --- | --- | --- |
| `input_number.predbat_charge_rate` | Predbat Charge Rate | 0 | 10000 | 100 |
| `input_number.predbat_discharge_rate` | Predbat Discharge Rate | 0 | 10000 | 100 |

**Input numbers** (number type, unit: %):

| Entity ID | Name | Min | Max | Step |
| --- | --- | --- | --- | --- |
| `input_number.predbat_reserve` | Predbat Reserve | 4 | 100 | 1 |
| `input_number.predbat_charge_limit` | Predbat Charge Limit | 4 | 100 | 1 |

### Step 2 — Create a template sensor for battery SoC in kWh

Predbat requires a `soc_kw` sensor that reports battery state of charge in kWh. Add the following to your `configuration.yaml` (or a split template file):

```yaml
template:
  - sensor:
      - name: "Home Battery State of Charge kWh"
        unique_id: home_battery_soc_kwh
        unit_of_measurement: "kWh"
        state_class: measurement
        device_class: energy
        state: >
          {{ (states('sensor.YOUR_BATTERY_SOC_PERCENT') | float(0) / 100)
             * YOUR_BATTERY_CAPACITY_KWH | round(2) }}
```

Replace `sensor.YOUR_BATTERY_SOC_PERCENT` with your battery's SoC entity (e.g. `sensor.byd_battery_box_premium_hv_state_of_charge`) and `YOUR_BATTERY_CAPACITY_KWH` with your usable battery capacity in kWh (e.g. `10.0`). Update `soc_kw` in `apps.yaml` to match the entity ID of this new sensor (it will be `sensor.home_battery_state_of_charge_kwh`).

### Step 3 — Configure shell_command and create utility meters

Add the following to your `configuration.yaml`. Replace `192.168.1.100` with the IP address of your Fronius inverter:

```yaml
shell_command:
  fronius_force_charge: >
    python3 /config/fronius_battery_control.py
    --host 192.168.1.100
    --action force_charge
    --rate {{ charge_power }}
    --rvrt 900

  fronius_force_discharge: >
    python3 /config/fronius_battery_control.py
    --host 192.168.1.100
    --action force_discharge
    --rate {{ discharge_power }}
    --rvrt 900

  fronius_charge_freeze: >
    python3 /config/fronius_battery_control.py
    --host 192.168.1.100
    --action hold
    --rvrt 900

  fronius_discharge_freeze: >
    python3 /config/fronius_battery_control.py
    --host 192.168.1.100
    --action hold
    --rvrt 900

  fronius_reset: >
    python3 /config/fronius_battery_control.py
    --host 192.168.1.100
    --action reset
```

The `--rvrt 900` flag instructs the inverter to revert to automatic mode after 15 minutes if no further commands are received. Predbat re-issues commands every 5 minutes, so this acts as a safety fallback.

Also create daily [utility meter](https://www.home-assistant.io/integrations/utility_meter/) helpers for the energy sensors that Predbat requires. Add the following to `configuration.yaml`:

```yaml
utility_meter:
  daily_home_energy_use:
    source: sensor.solarnet_energy_consumed
    name: Daily Home Energy Use
    cycle: daily
  daily_grid_draw_energy:
    source: sensor.solarnet_energy_real_consumed
    name: Daily Grid Draw Energy
    cycle: daily
  daily_grid_feed_in_energy:
    source: sensor.solarnet_energy_real_produced
    name: Daily Grid Feed-in Energy
    cycle: daily
  daily_solar_energy:
    source: sensor.solarnet_energy_year
    name: Daily Solar Energy
    cycle: daily
```

**Note:** The exact source sensor names depend on your Fronius integration version and configuration. Check the entities available under the Fronius integration in Home Assistant and use the cumulative energy (kWh) sensors for your system. The names above are examples — yours may differ.

Restart Home Assistant after making these changes to `configuration.yaml`.

### Step 4 — Create bridge automations

These automations watch the `input_boolean` helpers and call the shell commands. Add them via Settings → Automations, or paste the YAML directly into your `automations.yaml`.

```yaml
- alias: "Predbat Bridge — Force Charge"
  trigger:
    - platform: state
      entity_id: input_boolean.predbat_charge_start
      to: "on"
  action:
    - service: shell_command.fronius_force_charge
      data:
        charge_power: "{{ states('input_number.predbat_charge_rate') | int }}"

- alias: "Predbat Bridge — Charge Freeze"
  trigger:
    - platform: state
      entity_id: input_boolean.predbat_charge_freeze
      to: "on"
  action:
    - service: shell_command.fronius_charge_freeze

- alias: "Predbat Bridge — Force Discharge"
  trigger:
    - platform: state
      entity_id: input_boolean.predbat_discharge_start
      to: "on"
  action:
    - service: shell_command.fronius_force_discharge
      data:
        discharge_power: "{{ states('input_number.predbat_discharge_rate') | int }}"

- alias: "Predbat Bridge — Discharge Freeze"
  trigger:
    - platform: state
      entity_id: input_boolean.predbat_discharge_freeze
      to: "on"
  action:
    - service: shell_command.fronius_discharge_freeze

- alias: "Predbat Bridge — Reset (any mode off)"
  trigger:
    - platform: state
      entity_id:
        - input_boolean.predbat_charge_start
        - input_boolean.predbat_charge_freeze
        - input_boolean.predbat_discharge_start
        - input_boolean.predbat_discharge_freeze
      to: "off"
  condition:
    - condition: state
      entity_id: input_boolean.predbat_charge_start
      state: "off"
    - condition: state
      entity_id: input_boolean.predbat_charge_freeze
      state: "off"
    - condition: state
      entity_id: input_boolean.predbat_discharge_start
      state: "off"
    - condition: state
      entity_id: input_boolean.predbat_discharge_freeze
      state: "off"
  action:
    - service: shell_command.fronius_reset

- alias: "Predbat Bridge — Keep Alive"
  trigger:
    - platform: time_pattern
      minutes: "/5"
  action:
    - choose:
        - conditions:
            - condition: state
              entity_id: input_boolean.predbat_charge_start
              state: "on"
          sequence:
            - service: shell_command.fronius_force_charge
              data:
                charge_power: "{{ states('input_number.predbat_charge_rate') | int }}"
        - conditions:
            - condition: state
              entity_id: input_boolean.predbat_charge_freeze
              state: "on"
          sequence:
            - service: shell_command.fronius_charge_freeze
        - conditions:
            - condition: state
              entity_id: input_boolean.predbat_discharge_start
              state: "on"
          sequence:
            - service: shell_command.fronius_force_discharge
              data:
                discharge_power: "{{ states('input_number.predbat_discharge_rate') | int }}"
        - conditions:
            - condition: state
              entity_id: input_boolean.predbat_discharge_freeze
              state: "on"
          sequence:
            - service: shell_command.fronius_discharge_freeze
```

The keep-alive automation re-issues the active command every 5 minutes. This is necessary because the Fronius inverter's `RvrtTms` register causes it to silently revert to automatic mode if control commands are not periodically refreshed. See the [fronius-modbus-control README](https://github.com/knackerbrot/fronius-modbus-control#the-rvrttms-gotcha) for more detail.

### Step 5 — Configure apps.yaml

Edit `apps.yaml`:

- Set `soc_percent` to your battery's SoC entity (varies by battery model)
- Set `soc_kw` to the template sensor created in Step 2
- Set `soc_max`, `battery_rate_max`, `inverter_limit`, `inverter_limit_charge` and `inverter_limit_discharge` for your system
- Set `export_limit` if your grid connection has a software export cap
- Configure your energy rates — see [Energy Rates](energy-rates.md)
- Delete the `template: True` line to allow Predbat to start

### Fronius Notes

- The Fronius integration provides power sensors named `sensor.solarnet_power_battery`, `sensor.solarnet_power_photovoltaics`, `sensor.solarnet_power_load` and `sensor.solarnet_power_grid`. These entity names are standard for the HA Fronius integration and should not need changing.
- The `grid_power_invert: true` and `load_power_invert: true` settings in the template are required because Fronius reports these values with the opposite sign convention to what Predbat expects.
- If your inverter has a `RvrtTms` register that is stuck at a non-zero value from a previous session, battery control commands may revert unexpectedly. See the [fronius-modbus-control README](https://github.com/knackerbrot/fronius-modbus-control#the-rvrttms-gotcha) for how to resolve this.

## GoodWe

GoodWe hybrid inverters (ET, EH, ESA and similar) are read and controlled locally by the [GoodWe Inverter integration](https://github.com/mletenay/home-assistant-goodwe-inverter), the Marketplace version of Home Assistant's built-in GoodWe integration with more controls.
Predbat has no built-in GoodWe inverter type, so it uses a custom inverter definition and controls the inverter through Home Assistant services and scripts.

There are two ways to control a GoodWe, depending on what your inverter exposes:

- **EMS control** (recommended): if your inverter has `select.goodwe_ems_mode` and `number.goodwe_ems_power_limit`, Predbat can charge, force export, freeze charge and freeze export. EMS control may need a firmware update through the SolarGo app before these appear
- **Operation mode control**: older inverters without EMS (e.g. the GW10KL-ET) only have the operation mode select (`general`, `eco_charge`, `eco_discharge`, ...). Predbat can charge the battery from the grid but can't force an export

Thanks @dmacwalter for the EMS configuration and @bpinto for the operation mode configuration.

### GoodWe EMS control

GoodWe's EMS has no target SoC: you give it a mode and a power setpoint (the EMS power limit, called "Xset"), and it keeps going until told otherwise. The right mode also depends on the time of day and how much solar there is.
So Predbat drives the inverter through Home Assistant scripts that pick the EMS mode and setpoint each time they run, plus a follow-through automation that re-checks every minute between Predbat's cycles.
Predbat writes the charge and export power it wants into two `input_number` helpers, which the scripts read.

The setup below is a simplified starting point. dmacwalter's full configuration, which has run since September 2026 on a GW9.99K-EH (10 kW, 5.4 kW export limit, 22.4 kWh battery), is kept up to date in [dmacwalter/predbat-goodwe-ems](https://github.com/dmacwalter/predbat-goodwe-ems) as a working reference.
It adds solar-forecast-aware charging, `sell_power` export when the surplus is above the export limit or the AC output would go over the inverter's ceiling, an export limit watchdog and a battery taper guard. Read it alongside the notes below if you want to go further.

- Install the GoodWe Inverter integration from the [Marketplace](install.md#hacs-and-the-marketplace) (or from HACS on Home Assistant 2026.10 or older), and check that `select.goodwe_ems_mode` and `number.goodwe_ems_power_limit` exist.
  Set the inverter's operation mode (`select.goodwe_inverter_operation_mode`) to `general`
- Copy the template [goodwe.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/goodwe.yaml) over your `apps.yaml`
- Create two helpers (Settings / Devices & services / Helpers / Create helper / Number), `input_number.predbat_charge_rate` and `input_number.predbat_discharge_rate`, from 0 to at least your **battery_rate_max** in W, step 100, display mode Input field.
  If the maximum is lower than **battery_rate_max**, Predbat's writes to them fail without an error
- Create the four scripts and the follow-through automation below. In the export script, set `cap` to a little below your grid export limit and `rate_max` to your **battery_rate_max**.
  The scripts use Solcast's `sensor.solcast_pv_forecast_power_now` to tell day from night, because the inverter occasionally stops its AC output in full sun and live PV alone would then look like night
- In `apps.yaml` set **soc_max** to your battery size in kWh, **battery_rate_max** to the battery's maximum charge/discharge power in W, **inverter_limit** to the inverter's AC rating, **inverter_limit_charge** to its grid charge limit, and **export_limit** to your network's export limit
- Turn on **switch.predbat_set_export_freeze** if you want Predbat to use freeze export
- Delete the `template: True` line and restart Predbat

Scripts (Settings / Automations & scenes / Scripts, edit in YAML, or paste into `scripts.yaml`). They all write the setpoint before the mode, skip writing when the inverter is already in the right state, and are `mode: queued` because Predbat sends the charge stop and export stop together:

```yaml
predbat_charge:
  alias: Predbat - force charge
  description: "Night: charge_battery at Predbat's rate. Daylight: Predbat's rate is the total battery charge, solar first, so buy_power imports only what the solar surplus doesn't cover, or auto when the surplus covers it all."
  mode: queued
  max: 5
  variables:
    day: "{{ states('sensor.solcast_pv_forecast_power_now') | float(0) >= 500 }}"
    rate: >-
      {% set rate_max = 9600 %}
      {% set req = states('input_number.predbat_charge_rate') | float(0) %}
      {{ rate_max if req <= 0 else [req, rate_max] | min }}
    surplus: >-
      {% set pv = states('sensor.pv_power') | float(0) %}
      {{ ([pv - states('sensor.house_consumption') | float(0), 0] | max) if pv >= 300 else 0 }}
    grid: "{{ (rate | float - surplus | float) if day else rate | float }}"
    target_mode: "{{ 'charge_battery' if not day else ('buy_power' if grid | float >= 500 else 'auto') }}"
    setpoint: "{{ 10000 if target_mode == 'auto' else ((([grid | float, 500] | max) / 100) | round(0) | int) * 100 }}"
  sequence:
    - alias: Already in the right mode at about this setpoint - nothing to write
      if:
        - condition: template
          value_template: "{{ is_state('select.goodwe_ems_mode', target_mode) and (states('number.goodwe_ems_power_limit') | float(0) - setpoint | float(0)) | abs < 200 }}"
      then:
        - stop: Already charging
    - alias: Clear stale mode state, unless already in auto or the target mode
      if:
        - condition: template
          value_template: "{{ states('select.goodwe_ems_mode') not in ['auto', target_mode] }}"
      then:
        - action: select.select_option
          target:
            entity_id: select.goodwe_ems_mode
          data:
            option: auto
        - delay:
            seconds: 2
    - alias: Setpoint first - this is what makes it stick
      action: number.set_value
      target:
        entity_id: number.goodwe_ems_power_limit
      data:
        value: "{{ setpoint | int }}"
    - action: select.select_option
      target:
        entity_id: select.goodwe_ems_mode
      data:
        option: "{{ target_mode }}"

predbat_freeze:
  alias: Predbat - freeze battery
  description: "Used for both freeze charge and freeze export. Freeze/hold charge: auto with a solar surplus, otherwise battery_standby at 0 W (hard hold). Freeze exporting (including Demand [Freeze exporting]): discharge_pv at 0 W with a surplus, otherwise auto."
  mode: queued
  max: 5
  variables:
    pv: "{{ states('sensor.pv_power') | float(0) }}"
    surplus: "{{ ([pv - states('sensor.house_consumption') | float(0), 0] | max) if pv >= 300 else 0 }}"
    cur: "{{ states('select.goodwe_ems_mode') }}"
    target_mode: >-
      {% if 'Freeze exporting' in states('predbat.status') %}
        {{ 'discharge_pv' if surplus > (200 if cur == 'discharge_pv' else 500) and states('sensor.battery_state_of_charge') | float(0) < 95 else 'auto' }}
      {% else %}
        {{ 'auto' if surplus > (200 if cur == 'auto' else 500) else 'battery_standby' }}
      {% endif %}
    target_xset: "{{ 10000 if target_mode == 'auto' else 0 }}"
  sequence:
    - alias: Already in the right state - nothing to write
      if:
        - condition: template
          value_template: "{{ is_state('select.goodwe_ems_mode', target_mode) and states('number.goodwe_ems_power_limit') | float(-1) == target_xset | float }}"
      then:
        - stop: Already holding
    - alias: Setpoint first - 0 makes battery_standby a hold rather than a charge
      action: number.set_value
      target:
        entity_id: number.goodwe_ems_power_limit
      data:
        value: "{{ target_xset | int }}"
    - action: select.select_option
      target:
        entity_id: select.goodwe_ems_mode
      data:
        option: "{{ target_mode }}"

predbat_export:
  alias: Predbat - force export
  description: "Night: discharge_battery at Predbat's rate. Daylight: discharge_pv, which never charges the battery and respects the export limit, at least 1000 W."
  mode: queued
  max: 5
  variables:
    pv: "{{ states('sensor.pv_power') | float(0) }}"
    load: "{{ states('sensor.house_consumption') | float(0) }}"
    night: "{{ pv < 1000 and states('sensor.solcast_pv_forecast_power_now') | float(0) < 1000 }}"
    target_mode: "{{ 'discharge_battery' if night else 'discharge_pv' }}"
    setpoint: >-
      {% set cap = 5200 %}
      {% set rate_max = 9600 %}
      {% set req = states('input_number.predbat_discharge_rate') | float(0) %}
      {% set headroom = cap - pv + load %}
      {% set target = headroom if req <= 0 else [req, headroom] | min %}
      {% set target = [target, 1000] | max if target_mode == 'discharge_pv' else target %}
      {{ ((([[target, 0] | max, rate_max] | min) / 100) | round(0) | int) * 100 }}
  sequence:
    - alias: Inverter readings unavailable - release to auto rather than guess
      if:
        - condition: template
          value_template: "{{ not (states('sensor.battery_state_of_charge') | is_number and states('sensor.pv_power') | is_number and states('sensor.house_consumption') | is_number) }}"
      then:
        - action: number.set_value
          target:
            entity_id: number.goodwe_ems_power_limit
          data:
            value: 10000
        - action: select.select_option
          target:
            entity_id: select.goodwe_ems_mode
          data:
            option: auto
        - stop: Readings unavailable - inverter left in auto
    - alias: No export headroom at night - release to auto
      if:
        - condition: template
          value_template: "{{ target_mode == 'discharge_battery' and setpoint | int < 200 }}"
      then:
        - action: number.set_value
          target:
            entity_id: number.goodwe_ems_power_limit
          data:
            value: 10000
        - action: select.select_option
          target:
            entity_id: select.goodwe_ems_mode
          data:
            option: auto
        - stop: No export headroom - inverter left in auto
    - alias: Already in the right mode at about this setpoint - nothing to write
      if:
        - condition: template
          value_template: "{{ is_state('select.goodwe_ems_mode', target_mode) and (states('number.goodwe_ems_power_limit') | float(0) - setpoint | float(0)) | abs < 200 }}"
      then:
        - stop: Already exporting
    - alias: Clear stale mode state, unless already in the target mode
      if:
        - condition: template
          value_template: "{{ states('select.goodwe_ems_mode') not in ['auto', target_mode] }}"
      then:
        - action: select.select_option
          target:
            entity_id: select.goodwe_ems_mode
          data:
            option: auto
        - delay:
            seconds: 2
    - alias: Setpoint first - this is what makes it stick
      action: number.set_value
      target:
        entity_id: number.goodwe_ems_power_limit
      data:
        value: "{{ setpoint | int }}"
    - action: select.select_option
      target:
        entity_id: select.goodwe_ems_mode
      data:
        option: "{{ target_mode }}"

predbat_stop:
  alias: Predbat - release to auto
  description: Used for both charge stop and export stop
  mode: queued
  max: 5
  sequence:
    - action: number.set_value
      target:
        entity_id: number.goodwe_ems_power_limit
      data:
        value: 10000
    - action: select.select_option
      target:
        entity_id: select.goodwe_ems_mode
      data:
        option: auto
```

The follow-through automation is needed because Predbat sends one command when a charge, export or freeze starts and expects the inverter to stop at the target SoC by itself, which GoodWe can't do.
Every minute while Predbat is in control, it holds the battery once a charge reaches Predbat's target SoC, releases to auto once an export reaches it, re-runs the scripts so the mode follows the solar, and keeps freeze export applied.
It reads the target SoC from the `detail` attribute of `predbat.status` (e.g. "target 90%"):

```yaml
alias: Predbat GoodWe follow-through
description: Makes the GoodWe follow Predbat's plan between Predbat's 5-minute cycles
mode: single
max_exceeded: silent
triggers:
  - trigger: time_pattern
    minutes: /1
conditions:
  - condition: state
    entity_id: select.predbat_mode
    state: Control charge & discharge
  - condition: state
    entity_id: switch.predbat_set_read_only
    state: "off"
  - alias: Predbat isn't in the middle of a cycle
    condition: state
    entity_id: switch.predbat_active
    state: "off"
    for:
      seconds: 20
  - condition: template
    value_template: "{{ states('sensor.battery_state_of_charge') | is_number }}"
actions:
  - variables:
      status: "{{ states('predbat.status') }}"
      soc: "{{ states('sensor.battery_state_of_charge') | float(0) }}"
      ems: "{{ states('select.goodwe_ems_mode') }}"
      tgt: >-
        {% set m = (state_attr('predbat.status', 'detail') or '') | regex_findall('([0-9]+(?:\\.[0-9]+)?)%') %}
        {{ (m | last | float) if m | count > 0 else -1 }}
  - choose:
      - alias: Charge reached Predbat's target - hold until the next cycle
        conditions:
          - condition: template
            value_template: "{{ status.startswith('Charging') and tgt > 0 and soc >= tgt and ems in ['charge_battery', 'buy_power', 'auto'] }}"
        sequence:
          - action: script.predbat_freeze
      - alias: Still charging - keep the mode following day/night
        conditions:
          - condition: template
            value_template: "{{ status.startswith('Charging') and tgt > 0 and soc < tgt - 1 and ems != 'battery_standby' }}"
        sequence:
          - action: script.predbat_charge
      - alias: Export reached Predbat's target - release to auto
        conditions:
          - condition: template
            value_template: "{{ status.startswith('Exporting') and tgt >= 0 and soc < tgt and ems in ['discharge_pv', 'discharge_battery'] }}"
        sequence:
          - action: script.predbat_stop
      - alias: Still exporting - keep the mode following day/night
        conditions:
          - condition: template
            value_template: "{{ status.startswith('Exporting') and tgt >= 0 and soc > tgt + 1 }}"
        sequence:
          - action: script.predbat_export
      - alias: Freeze or hold - keep the mode following the solar surplus
        conditions:
          - condition: template
            value_template: "{{ 'Freeze' in status or 'Hold for car' in status or 'Hold for iBoost' in status or status.startswith('Hold charging') }}"
        sequence:
          - action: script.predbat_freeze
```

Notes on GoodWe EMS behaviour (tested by dmacwalter day and night, and retested after the 27 Oct 2026 firmware update):

| EMS mode | What the setpoint means | Use |
| :--- | :--- | :--- |
| `auto` | ignored | Normal running, and the release state (setpoint 10000) |
| `buy_power` | grid import target; solar stays free and the battery gets the surplus plus the setpoint | Daytime grid top-up. Since the firmware update a 0 W setpoint still imports about 0.5 kW in daylight, so don't use it below about 500 W |
| `charge_battery` / `battery_standby` | battery charge power (the two modes behave the same) | Night grid charge. A 0 W setpoint is a hard hold; 10000 W is a charge request |
| `discharge_pv` / `discharge_battery` | battery discharge power (the same at night) | Export and freeze export. `discharge_pv` never charges the battery and respects the export limit; at 0 W it holds the battery and exports the surplus |
| `sell_power` | grid export target | Export when the surplus is above the export limit. It does **not** respect the inverter's export limit (8.5 kW seen with a full battery), so cap the setpoint yourself and watch it |
| `export_ac`, `conserve`, `charge_pv`, `import_ac` | | Avoid: they curtail PV, or run the house from the grid in daylight |

- **Write order matters.** Always write the EMS power limit before the EMS mode, or the setpoint doesn't stick. Go via `auto` (and wait about 2 seconds) when leaving another forced mode
- Charging with `charge_battery` in daylight lets the grid fill every cloud dip, which is why the charge script uses `buy_power` in daylight.
  Predbat's charge rate is the total battery charge rate, solar first, so the script asks `buy_power` only for what the solar surplus doesn't cover. Asking for the full rate would import it on top of all the solar, and once PV plus the setpoint goes over the battery's limit (about 10 kW) `buy_power` curtails PV.
  In broken cloud the script can switch between `auto` and `buy_power` each minute; a smoothed surplus sensor, or about 300 W of hysteresis, stops that
- In daylight force export, `discharge_pv` can't charge the battery, so PV above the house load plus the export limit is curtailed. The template sets **inverter_can_charge_during_export** to `false` so Predbat plans for that. dmacwalter's export script switches to `sell_power` instead, which keeps that solar
- Asking for more AC output than the inverter's ceiling (about 10 kW) minus the house load pins the output at the ceiling, curtails PV and drains the battery, so cap export setpoints at the AC ceiling minus house load minus about 300 W
- On the tested unit the grid-only charge limit is about 7 kW (set **inverter_limit_charge** to match), PV charging reaches about 10 kW, and battery discharge about 5 kW
- Near full, once the battery limits its charge current to 15 A or less, `auto` hunts and curtails PV for 20-50 minutes; holding `discharge_pv` near 0 W exports the surplus cleanly instead (dmacwalter's taper guard automation does this)
- GoodWe isn't a feed-in-first inverter: in freeze export, PV above the house load plus the export limit is clipped rather than charged into the battery
- Predbat doesn't set the battery reserve, and setting the depth of discharge above the current SoC doesn't make the inverter charge from the grid
- The tested inverter cut out on heat at about 66 °C radiator temperature. Lowering `number.goodwe_grid_export_limit` as it heats up, plus a fan, stopped that
- Predbat shows freeze export in `predbat.status` as "Freeze exporting" during an export slot, but as "Demand [Freeze exporting]" when **switch.predbat_set_freeze_export_during_demand** is on. During demand Predbat doesn't call the freeze export service, it only sets the charge rate to 0, so the scripts and the follow-through look for "Freeze exporting" anywhere in the status rather than at the start, and the follow-through is what applies freeze export during demand
- Put service keys at the top level of each Predbat service entry, not under a nested `data:` block: Predbat passes a nested block to Home Assistant as a key called `data`, which it rejects with "not a valid option at 'data'"
- Quote every `HH:MM:SS` time in `apps.yaml` (e.g. `"11:00:00"`). Unquoted, YAML reads it as a number of seconds and Predbat fails with `'int' object has no attribute 'count'`
- Multiple GoodWe inverters in parallel haven't been tested with EMS control

### GoodWe operation mode control

Without EMS controls, Predbat can still charge the battery from the grid at a set rate and to a target SoC, by switching the inverter between `eco_charge` (charge) and `general` (self-use) operation modes:

- Copy the template [goodwe.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/goodwe.yaml) over your `apps.yaml`, and replace its inverter definition and control section with the following.
  Predbat writes the charge target SoC to the Eco mode SoC and the charge rate to the Eco mode power (both in %), so the services only have to change the operation mode:

```yaml
  inverter:
    name: "GoodWe operation mode"
    has_rest_api: false
    has_mqtt_api: false
    output_charge_control: "power"
    charge_control_immediate: false
    current_dp: 1
    charge_discharge_with_rate: false
    has_charge_enable_time: false
    has_discharge_enable_time: false
    has_target_soc: true
    target_soc_used_for_discharge: false
    has_reserve_soc: false
    has_timed_pause: false
    time_button_press: false
    support_charge_freeze: false
    support_discharge_freeze: false
    support_feedin_first: false
    has_ge_inverter_mode: false
    has_ge_eco_toggle: false
    has_idle_time: false
    has_time_window: false
    charge_time_format: "S"
    charge_time_entity_is_option: false
    can_span_midnight: true
    clock_time_format: "%Y-%m-%d %H:%M:%S"
    num_load_entities: 1
    soc_units: "%"
    write_and_poll_sleep: 2

  charge_limit:
    - number.goodwe_eco_mode_soc
  charge_rate_percent:
    - number.goodwe_eco_mode_power
  discharge_rate_percent:
    - number.goodwe_eco_mode_power

  charge_start_service:
    service: select.select_option
    entity_id: select.goodwe_inverter_operation_mode
    option: eco_charge
  charge_stop_service:
    service: select.select_option
    entity_id: select.goodwe_inverter_operation_mode
    option: general
```

- Run Predbat in "Control charge" mode, as there is no forced export
- Predbat doesn't set the battery reserve here. `number.goodwe_depth_of_discharge_on_grid` is a depth of discharge rather than a minimum SoC, so pointing Predbat's **reserve** at it would set the opposite of what Predbat intends. Set it to suit your battery in the GoodWe app
- In `eco_charge` the inverter doesn't discharge the battery, so during a hold charge (target SoC below the current SoC) the battery is held rather than used down to the target. Predbat replans around this each cycle

## Growatt Cloud OpenAPI

**Experimental**

Predbat's built-in Growatt component uses Growatt's public OAuth OpenAPI. On Predbat.com, connect the Growatt account in inverter setup, approve access in Growatt, then select the authorised inverter. The service stores and refreshes the OAuth credential and supplies the selected serial and regional API base to the engine. Do not paste a Growatt account password into Predbat.

The component publishes live SoC, battery, grid, PV and load power, device ratings and the available daily energy counters. With automatic setup enabled, it also creates Predbat's standard schedule controls and registers the inverter as `GrowattCloud`.

To check an installation from the command line, run the component once from `apps/predbat`. It runs one read-only cycle with automatic configuration on: it discovers the inverter, reads its telemetry and its slot table, prints the `Set arg` lines automatic setup would apply and a summary per inverter, and writes nothing to the inverter.

```bash
python3 growatt.py --config /path/to/apps.yaml
python3 growatt.py --key <access token> --serial SPH123456
```

`--config` reads the `growatt_` settings, `user_id`, `supabase_url` and `supabase_key` from an apps.yaml, resolving `!secret` as Predbat does, and any option given alongside it overrides the file. The access token can also come from the `GROWATT_KEY` environment variable. An expired token can only be refreshed through Predbat.com, which needs the token hash, the instance's user id and the Supabase URL and key, all present in a Predbat.com-generated apps.yaml. Run `python3 growatt.py --help` for every option.

`--write-test charge`, `export`, `hold` or `all` then tests control on the real inverter. It first reads what the inverter holds (`enable_control` and the slot table) and saves it to a `growatt_snapshot_<serial>_<time>.json` file. It then, for each test in turn, writes a slot starting now, reads it back, watches the battery and puts the saved slot table back. Growatt uploads telemetry only about every five minutes, so a test judges only readings taken after its write: it watches for up to `--minutes` (default 12) and stops early once it has two. Every write, including each restore, is confirmed by reading it back and retried if it does not read back as written. Charge and export run at `--power` watts (default 1000) and hold uses a 0% charge slot. At the end `enable_control` goes back to what it was. The restore also runs if the test fails or is interrupted. If the process is killed outright, `--restore <snapshot file>` writes the saved settings back. Make sure no running Predbat instance is controlling the inverter during a write test, as it would overwrite the test slots.

```bash
python3 growatt.py --config /path/to/apps.yaml --write-test all
```

Before enabling control for a first tester:

1. Start with `growatt_control_enable: false` and confirm the five power-flow values and their signs against the Growatt app. Predbat should show battery power negative while charging and positive while discharging, and grid power negative while importing
2. Confirm the reported battery capacity, battery maximum power and inverter rating
3. Set the customer's real `export_limit` manually if it is below the inverter rating
4. Enable control and test one future charge window at a modest rate. Growatt receives UTC slots, so confirm the Growatt app shows the intended local time after conversion. The Predbat log records each slot table sent, as an `Info: Growatt API request /oauth2/deviceDispatch` line
5. Let that charge reach its target inside the window. The log shows `holding the charge slot at 0% power`; confirm the battery then neither charges nor discharges (the house runs from the grid) for the rest of the window. If the battery discharges instead, a 0% slot does not hold on that model: report it
6. Within 10 minutes `sensor.predbat_growatt_<serial>_dispatch_slots` should show the same table, read back from the device. A `slot table read-back was not understood` warning means the read answer has a shape Predbat does not know yet: report the logged answer
7. Let the charge slot end and confirm the empty table Predbat then writes actually clears it in the Growatt app and in the read-back sensor
8. Test an export window above the inverter's own minimum SoC. The log shows `export command sent: discharge at N%`; confirm the battery exports at that power, that the command is renewed every few minutes, and that it stops (`export command stopped`) at Predbat's software floor or the window's end
9. Turn on `switch.predbat_set_read_only` and confirm the log shows `OpenAPI control released` and the inverter returns to the mode set in the Growatt app

The important limitation is that Growatt's public dispatch has no writable SoC target or reserve. Predbat watches telemetry, which Growatt updates about every five minutes: at the charge target it keeps the charge slot at 0% power so the battery holds, and at the greater of the planned export floor and the inverter's reported `dischargeCutOffSOC` it stops the export command. This can react up to one upload (about five minutes) late, and ordinary self-consumption after a slot is removed may still use the battery down to its local inverter minimum. For that reason Predbat's reserve functions are off for this inverter. Treat the first live run as a hardware test, not as confirmation that every Growatt model behaves identically.

If the customer cannot use the OpenAPI route, the existing Solar Assistant setup below remains available.

## Growatt with Solar Assistant

You need to have a Solar Assistant installation <https://solar-assistant.io>

Growatt has two popular series of inverters, SPA and SPH. Copy the template that matches your model from templates over the top of your `apps.yaml`, and edit inverter and battery settings as required. Yours may have different entity IDs on Home Assistant.

## Hanchu ESS Cloud

**Experimental**

Predbat has a built-in Hanchu ESS Cloud integration that talks to the Hanchu cloud directly, using the e-mail address and password you sign into the Hanchu phone app with. It needs no Home Assistant integration and no bridge script. It replaces the older setup that drove Predbat through the [hanchu-ess-ha](https://github.com/upton68/hanchu-ess-ha) integration and a bridge script; if you still run that, its guide is now kept in [that integration's own docs](https://github.com/upton68/hanchu-ess-ha/blob/main/docs/predbat-bridge.md). Use one or the other, not both.

Hanchu publish no API specification, so this integration was built by reading open-source Home Assistant integrations and has so far been tested on only a couple of units. Please report what you see. Every request and response is traced to the log by default, which is what an issue report needs; once everything works you can set `hanchu_api_debug: False` to quieten the log, and turn it back on before reporting a problem.

Copy the template [hanchu.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/hanchu.yaml) over your `apps.yaml` and set `hanchu_account` and `hanchu_password` (keep them in `secrets.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets)). With `hanchu_automatic: True` Predbat finds your inverter and wires up its sensors and controls for you. Set `hanchu_control_enable: False` to monitor only.

With `hanchu_automatic: True` Predbat's discovery also sets **switch.predbat_inverter_hybrid** from the inverter's AC-coupled setting: off when it reports AC coupling, on otherwise, and left alone when the unit does not report it (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml.md#inverter_hybrid_override) to manage the switch yourself.

If you set `load_today`, `import_today`, `export_today` or `pv_today` in `apps.yaml` yourself, your entry is kept and the automatic setup fills in only the ones you leave out. Any sensor you set must be a cumulative kWh total for the day that Home Assistant records history for.

If your EV charger is wired outside the Hanchu meter, leave `import_today` to the automatic setup: turn **switch.predbat_car_energy_reported_load** off and configure your car's energy sensor (`car_charging_energy`), and Predbat adds the car's charging to today's cost itself - see [Car charging](car-charging.md). Pointing `import_today` at a smart meter sensor that already includes the car as well would count the car twice.

### Hanchu ESS Cloud inverter control

- **Timed slots in User-defined mode.** Predbat drives the inverter through its three charge and three discharge time slots, and sets the User-defined work mode (3) whenever it writes a window. If your inverter accepts the windows but ignores them, set `hanchu_work_mode_control: False`, choose the mode that does honour them yourself, and please report it.
- **Your Hanchu app schedule is cleared.** At its first write Predbat writes all six slots, and sets the ones its plan does not use to 00:00-00:00. In User-defined mode every enabled slot runs, so a slot left over from the app would run alongside Predbat's plan and fight it. Nothing is cleared while Predbat is only monitoring.
- **No Freeze Export.** The charge power limit only limits charging from the grid, so a zero charge rate cannot stop solar charging the battery. Predbat turns Freeze Export off and does not plan it, logging *Inverter 0 does not support discharge freeze - disabled*; forced export is not affected. If any inverter in a multi-inverter system does not support Freeze Export then it is turned off for all of them.
- **Holds.** Freeze charge and other holds are written as a charge slot at zero power. During a hold the grid-charge limit is also capped at the current SoC, so the battery cannot charge from the grid even if the zero-power setting does not take.
- **Hold charging above the target.** This inverter will not discharge at all while a charge slot is running, even when the battery is above the slot's target. When a charge slot is due but the battery is more than 1% above its target, and `switch.predbat_set_discharge_during_charge` is on, Predbat leaves the slot out so the battery covers the house down to the target. The slot is written again once the battery is within 1% of the target, and holds it there. A target below 20% is treated as 20%, the lowest charge target this hardware accepts.
- **SoC limits.** This hardware accepts a charge target of only 20-100% and a discharge floor of only 5-45%. Predbat clamps anything outside those ranges and says so in the log. The app's "Maximum Charge SOC" is never changed, because it limits solar charging too.
- **Write pacing.** All of Predbat's settings changes go to the cloud in one call per cycle, at most once per `hanchu_min_write_interval` seconds (default 60). Predbat sets a new window in stages (times, then target, then rates), so after each change it waits `hanchu_write_debounce` seconds (default 10) for the stages to finish and sends only the finished settings - otherwise a hold starting with a new window could briefly go out as a full-power charge from the grid. Set it to 0 to write on every change. A setting changed in the Hanchu app is noticed when Predbat next reads the settings back (every 30 minutes) and is put back.

### Hanchu ESS Cloud power ratings

Predbat looks your model up from the model code the inverter reports, and logs what it found, for example `Hanchu ... is a HESS-HY-S-5.0K (devModel 4): battery limit 5000 W, AC rating 5000 W`. The battery limit becomes `battery_rate_max` and the AC rating becomes `inverter_limit`, which is what Predbat plans with. What Predbat *writes* as a charge or discharge power limit stays within what the inverter is known to accept - the settings menu's maximum (0-5000 W on every unit seen so far), or a higher limit the inverter has been seen holding - and never above the model's battery limit, since a higher setting moves no more power (a HESS-HY-S-6.0K set to 6000 W still exports at 5000 W). On a larger unit Predbat logs that gap once, and forced charge and export windows run at that lower limit until the inverter is seen holding more. For a model Predbat does not know, it logs the code and falls back to the power limits the settings menu reports and the device holds - please report the code and your model so it can be added. Set `hanchu_battery_rate_max` or `hanchu_inverter_limit` to override either figure.

The API does not report a grid export limit, so if your connection is capped below the inverter rating (G98/G99) set `export_limit` yourself.

### Verifying with the Hanchu diagnostics CLI

A standalone CLI is included so you can check the integration against your own system before giving it control. Run it from the `apps/predbat` directory; with no mode option it is read-only:

```bash
cd apps/predbat
python3 hanchu.py --account you@example.com
```

You are prompted for the password (or set `HANCHU_PASSWORD`, or use `--config apps.yaml`). Useful options:

- `--serial <sn>` - pick one inverter when the account has several
- `--dump-menu FILE` - save the device's full settings menu as JSON
- `--write-test` - write a charge window three hours ahead, read it back and restore it; no energy moves
- `--live-window charge|export|freeze-charge|freeze-export|hold` - run that Predbat state on the inverter now, watch the battery, then restore the previous settings
- `--restore SNAPSHOT` - write back a snapshot that a test saved

## Huawei

Copy the Huawei template over your existing `apps.yaml` and modify all entity IDs, battery capacity and power limits for your own system:

<https://github.com/springfall2008/batpred/blob/main/templates/huawei.yaml>

Configure the Huawei inverter operating mode according to your installation. The example setup linked below has been tested using **Maximise self-consumption**.

Set `input_number.predbat_set_reserve_min` to a suitable minimum value for your battery system. This may be 12%, but some installations use a lower reserve.

Huawei systems may have different limits for AC grid charging, DC solar charging and battery discharge. Predbat can model these separately:

```yaml
  inverter_limit:
  - 11000

  battery_rate_max:
  - 5000

  inverter_limit_charge:
  - 5000

  inverter_limit_discharge:
  - 5000

  inverter_limit_charge_dc:
  - 5000
```

All values are in watts.

The tested Huawei Solar setup uses:

```yaml
  charge_start_service:
    service: huawei_solar.forcible_charge_soc
    device_id: YOUR_HUAWEI_DEVICE_ID
    target_soc: "{target_soc}"
    power: "{power}"

  charge_stop_service:
    service: huawei_solar.stop_forcible_charge
    device_id: YOUR_HUAWEI_DEVICE_ID

  discharge_start_service:
    service: huawei_solar.forcible_discharge_soc
    device_id: YOUR_HUAWEI_DEVICE_ID
    target_soc: "{target_soc}"
    power: "{power}"

  discharge_stop_service:
    service: huawei_solar.stop_forcible_charge
    device_id: YOUR_HUAWEI_DEVICE_ID
```

Start in Monitor or Read Only mode and test all Huawei service calls manually before enabling active control.

A more complete working example, including Home Assistant package sensors, EV charging and Manual API automations, is available here:

<https://github.com/JohanAlvedal/Predbat-setup>

## Indevolt Battery

Thanks to the work of @woutervg1994, Predbat can control the Indevolt plug-in battery using the HA Indevolt integration.  This has been tested with an Indevolt Powerflex 2000 ECO (CMS-SF2000).

The integration does not provide start/stop times or target SoC, only two service calls:

```text
  indevolt.charge     (device_id, target_soc, power)
  indevolt.discharge  (device_id, target_soc, power)
```

First, create four template sensors to convert Indevolt sensors into the formats that Predbat requires. Either add the following to your `configuration.yaml` or configure helper template entities via Devices & Services/Helpers.  Replace placeholders with the appropriate sensor names:

```yaml
template:
  - sensor:
      # SoC in kWh - the integration reports a percentage
      - name: "Indevolt SoC kWh"
        unique_id: indevolt_soc_kwh
        unit_of_measurement: "kWh"
        state_class: measurement
        device_class: energy
        state: >
          {{ (states('SOC_PERCENT')|float(0) / 100) * states('NOMINAL_CAPACITY')|float(0) }}

      # Inverted grid power - Predbat wants negative on import, INDEVOLT is opposite
      - name: "Indevolt Grid Power (inverted)"
        unique_id: indevolt_grid_power_inverted
        unit_of_measurement: "W"
        state_class: measurement
        device_class: power
        state: >
          {{ states('METER_POWER')|float(0) * -1 }}

      # House load power (optional, for the flow diagram)
      - name: "House Load Power"
        unique_id: house_load_power
        unit_of_measurement: "W"
        state_class: measurement
        device_class: power
        state: >
          {{ states('PV_POWER')|float(0) + states('METER_POWER')|float(0)
          + states('BATTERY_POWER')|float(0) }}

      # House load today, daily incrementing kWh
      - name: "House Load Today"
        unique_id: house_load_today
        unit_of_measurement: "kWh"
        state_class: total_increasing
        device_class: energy
        state: >
          {{ [ IMPORT_TODAY - EXPORT_TODAY + PV_TODAY
          + BATTERY_DISCHARGE_TODAY - BATTERY_CHARGE_TODAY, 0 ]|max }}
```

The custom house_load_today sensor is required and you cannot use grid import as solar generation that is used directly by the house never passes through the meter, so load would be under-stated.

Second, create three input_number helpers, indevolt_charge_rate and indevolt_discharge_rate with a range of 0 to your battery max values in W, and indevolt_charge_limit from 0 to 100 %.
These helpers are write targets only, the real values go as parameters to service calls but Predbat needs writeable entities.  Set the charge and discharge rate helpers initially to the battery's max power (e.g. 1200W).

Third, copy the supplied Indevolt `apps.yaml` over the top of the supplied one and edit for your system.  There are a number of placeholder entries that will need configuring for your system.

Fourth, you will need to set inverter and battery loss figures appropriately as the Indevolt round trip efficiency is below Predbat's default values.  Suggest setting input_number.predbat_battery_loss and input_number.predbat_battery_loss_discharge to 0.08 each, and input_number.predbat_inverter_loss to 0.04.<BR>
When Predbat has been running for a while suggest measuring your own values from the daily charge and discharge counters.

Fifth, turn the 'allow grid charging' switch to 'on' on the Indevolt battery, otherwise the battery won't charge from the grid and there'll be no indication as to why this is happening!

## Kostal Plenticore

Thanks to the work of @mbuhansen for this Predbat configuration for Kostal Plenticore inverters.  It should work with both the G1/G2 and G3 inverters.

- Copy the Kostal template over the top of your `apps.yaml`, and edit for your system.

- Create four new input_boolean and six input_number helpers using the HA UI:

```yaml
input_boolean.charge_start_service

input_boolean.discharge_start_service

input_boolean.charge_freeze_service

input_boolean.discharge_freeze_service

input_number.plenticore_max_charge    # this is how fast inverter has to charge in %, is set to -100 when charge from grid
Min value: -100
Max value: 0

input_number.plenticore_max_discharge  # this is how fast inverter has to charge in %, is set to 100 when discharge to grid
Min value: 0
Max value: 100

input_number.predbat_charge_limit      # this is the limit % Predbat is charging the battery to, can be used if charge limit is set to true
Min value: 0
Max value: 100

input_number.predbat_reserve           # this is used to set Min_soc in inverter, the minimum level to discharge the battery to
Min value: 0
Max value: 100

input_number.predbat_charge_rate       # This is the rate Predbat is charging the battery at, can be used if low power charge mode is Enabled, remember to switch from "write -100 charging" to "write power rate charging" in automation
Min value: 0
Max value: (Inverter Battery max charge in watt)

input_number.predbat_discharge_rate     # this is used to set battery discharge to zero
Min value: 0
Max value: (Inverter Battery max discharge in watt)
```

- To control the Kostal inverter you need to use a modbus/tcp connection, this is not a part of the Kostal integration. Add the following modbus configuration to your `configuration.yaml`:

```yaml
modbus:
    - name: kostalplenticore              # name on modbus connection
      type: tcp                           # Use TCP
      host: 192.168.xxx.xxx               # Modbus device IP-address
      port: 1502                          # Port to Modbus-server
```

- Next, create the automation that sends the modbus commands to the Kostal inverter integration, when each input_boolean is activated from Predbat.
Inside a charge slot it chooses between charging and holding from the `run_state` attribute of `predbat.status`, which starts with `Charging` only while Predbat is actually charging the battery.
Do not use `binary_sensor.predbat_charging` for this: it is on for the whole charge slot, including `Hold charging` and `Freeze charging`, so the automation would keep charging through a planned hold.
`run_state` needs Predbat v9.4.3 or later:

```yaml
alias: Predbat Charge / Discharge Control
description: ""
triggers:
  - trigger: state
    entity_id:
      - input_boolean.charge_start_service
    to:
      - "on"
    id: charge
    for:
      hours: 0
      minutes: 0
      seconds: 5
  - trigger: state
    entity_id:
      - input_boolean.discharge_start_service
    to: "on"
    id: Discharge
  - trigger: state
    entity_id:
      - input_boolean.charge_freeze_service
    to: "on"
    id: Charge freeze
  - trigger: state
    entity_id:
      - input_boolean.discharge_freeze_service
    to: "on"
    id: Discharge freeze
conditions: []
actions:
    - choose:
      - conditions:
          - condition: trigger
            id:
              - charge
        sequence:
          - repeat:
              sequence:
                - if:
                    - condition: template
                      value_template: >-
                        {{ (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                      enabled: true
                  then:
                    - delay:
                        hours: 0
                        minutes: 0
                        seconds: 45
                        milliseconds: 0
                    - repeat:
                        sequence:
                          - alias: Write -100 charging
                            action: modbus.write_register
                            metadata: {}
                            data:
                              slave: 71
                              address: 1028
                              hub: kostalplenticore
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack(states('input_number.plenticore_max_charge')
                                |float(0),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                                    unpack(pack(states('input_number.plenticore_max_charge')|float(0), ">f"), ">H")|abs }}
                                    ]
                            enabled: true
                          - alias: Write power rate charging
                            action: modbus.write_register
                            metadata: {}
                            data:
                              slave: 71
                              address: 1034
                              hub: kostalplenticore
                              value: |-
                                [
                                  {{ '0x%x' % unpack(pack((states('input_number.predbat_charge_rate')|float(0)) * -1, ">f"), ">H", offset=2) | abs }},
                                  {{ '0x%04x' % unpack(pack((states('input_number.predbat_charge_rate')|float(0)) * -1, ">f"), ">H") | abs }}
                                ]
                            enabled: false
                          - delay:
                              hours: 0
                              minutes: 0
                              seconds: 15
                              milliseconds: 0
                        while:
                          - condition: state
                            entity_id: input_boolean.charge_start_service
                            state: "on"
                          - condition: template
                            value_template: >-
                              {{ (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                            enabled: true
                      enabled: true
                  else:
                    - delay:
                        hours: 0
                        minutes: 0
                        seconds: 45
                        milliseconds: 0
                    - repeat:
                        sequence:
                          - alias: Write discharge rate zero
                            action: modbus.write_register
                            metadata: {}
                            data:
                              hub: kostalplenticore
                              address: 1040
                              slave: 71
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack(states('input_number.predbat_discharge_rate')
                                |float(0),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %    unpack(pack(states('input_number.predbat_discharge_rate') |float(0), ">f"), ">H")|abs }}
                                    ]
                            enabled: false
                          - alias: Write min SOC
                            action: modbus.write_register
                            metadata: {}
                            data:
                              hub: kostalplenticore
                              address: 1042
                              slave: 71
                              value: >
                                [ {{ '0x%x' %
                                unpack(pack((states('input_number.predbat_reserve')
                                |float(0) - 1),
                                    ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %    unpack(pack((states('input_number.predbat_reserve') |float(0) - 1), ">f"), ">H")|abs }}
                                    ]
                            enabled: true
                          - delay:
                              hours: 0
                              minutes: 0
                              seconds: 15
                              milliseconds: 0
                        while:
                          - condition: template
                            value_template: >-
                              {{ states('sensor.scb_battery_soc') | float <=
                              (states('predbat.best_charge_limit') | float +
                              1.0) }}
                          - condition: template
                            value_template: >-
                              {{ not (state_attr('predbat.status', 'run_state') or '').startswith('Charging') }}
                            enabled: true
                      enabled: true
              while:
                - condition: state
                  entity_id: input_boolean.charge_start_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Discharge
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 40
              milliseconds: 0
            enabled: true
          - repeat:
              sequence:
                - action: modbus.write_register
                  metadata: {}
                  data:
                    slave: 71
                    address: 1028
                    hub: kostalplenticore
                    value: >
                      [ {{ '0x%x' %
                      unpack(pack(states('input_number.plenticore_max_discharge')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.plenticore_max_discharge')|float(0), ">f"), ">H")|abs }}
                          ]
                  alias: Write 100 Discharge
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.discharge_start_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Charge freeze
          - condition: template
            value_template: |2-
                    {% set rate = states('sensor.predbat_rates') | float(0) %}
                    {% set high_rate = states('sensor.predbat_high_rate_export_cost_2') | float(0) %}
                    {{ rate < high_rate }}
            enabled: false
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 45
              milliseconds: 0
          - repeat:
              sequence:
                - action: modbus.write_register
                  data:
                    address: 1040
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [{{ '0x%04x' %
                      unpack(pack(states('input_number.predbat_discharge_rate')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.predbat_discharge_rate')|float(0), ">f"), ">H")|abs }}]
                  metadata: {}
                  alias: Write discharge rate
                  enabled: false
                - alias: Write min. SOC
                  action: modbus.write_register
                  data:
                    address: 1042
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [ {{ '0x%x' %
                      unpack(pack((states('input_number.predbat_reserve')
                      |float(0) - 1),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack((states('input_number.predbat_reserve')|float(0) - 1), ">f"), ">H")|abs }}
                          ]
                  metadata: {}
                  enabled: true
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.charge_freeze_service
                  state: "on"
      - conditions:
          - condition: trigger
            id:
              - Discharge freeze
        sequence:
          - delay:
              hours: 0
              minutes: 0
              seconds: 45
              milliseconds: 0
          - repeat:
              sequence:
                - action: modbus.write_register
                  data:
                    address: 1038
                    hub: kostalplenticore
                    slave: 71
                    value: >
                      [{{ '0x%04x' %
                      unpack(pack(states('input_number.predbat_charge_rate')
                      |float(0),
                          ">f"), ">H", offset=2) | abs }}, {{ '0x%04x' %
                          unpack(pack(states('input_number.predbat_charge_rate')|float(0), ">f"), ">H")|abs }}]
                  metadata: {}
                  alias: Write charge rate
                - delay:
                    hours: 0
                    minutes: 0
                    seconds: 15
                    milliseconds: 0
              while:
                - condition: state
                  entity_id: input_boolean.discharge_freeze_service
                  state: "on"
mode: queued
max: 10
```

## LuxPower

This requires the LuxPython component which integrates with your Lux Power inverter

- Copy the template `luxpower.yaml` from templates over the top of your `apps.yaml`, and edit inverter and battery settings as required

- Predbat should have access to the full usable capacity of your battery system. In the LuxPowerTek web portal (not the app), ensure that:

    - **System Charge SOC Limit (%)** is set to 100% (default).
    - **On-Grid Cut-Off SOC (%)** is set to 100% minus battery depth of discharge(%). Depending on your battery, this is typically between 20% and 0%.

- Make sure Predbat's minimum reserve is at least 1% above the inverter's **Start AC Charge SOC (%)**.
  The inverter rejects an AC charge SOC limit at or below Start AC Charge SOC. When Predbat turns charging off, for
  example outside a charge window or around an export, it writes its minimum reserve to that limit. That minimum is the
  higher of **input_number.predbat_set_reserve_min** (4% by default) and `battery_min_soc` (in the template, the
  inverter's On-Grid Cut-Off SOC). If it is too low, the write fails on every run with a warning like
  `Trying to write 4 to charge_limit didn't complete` and the status shows errors.
  Start AC Charge SOC is only shown in the LuxPowerTek app, not in the web portal, although some Home Assistant
  integrations (such as the LuxPower cloud integration) expose it as an `ac_charge_start_soc` number. Either:

    - raise `input_number.predbat_set_reserve_min` (and `predbat_set_reserve_min_1`, `_2`... for each further
      inverter) to at least Start AC Charge SOC + 1% - for example 6% if Start AC Charge SOC is 5%. Predbat then also
      plans never to use the battery below that level; or
    - lower Start AC Charge SOC in the LuxPowerTek app to below Predbat's minimum reserve.

- If you want to use Predbat in **Control charge** mode, go to the LuxPowerTek app or web portal and set all start and end time slots for AC Charge to `00:00`.
  For **Control charge and discharge** mode, set all AC Charge and Forced Discharge slots to `00:00`.
  Predbat only uses the first time slots and will set these automatically.

- LuxPower does not have a SoC max entity in kWh and the SoC percentage entity never reports the battery reaching 100%, so create the following template helper sensors:

```yaml
name: Lux SoC Max kWh
template:
  {{ (states("sensor.lux_battery_capacity_ah") |float) *
     (states("sensor.lux_battery_voltage_live") | float) / 1000}}
unit of measurement: kWh
device class: Energy
state class: Total
```

```yaml
name: Lux Battery SoC Corrected
template:
  {% set soc = states('sensor.lux_battery')|int %}
  {% set charging_stopped = states('sensor.lux_bms_limit_charge_live')|float == 0 %}
  {% if charging_stopped and soc > 97 %}
    100
  {% else %}
    {{ soc }}
  {% endif %}
unit of measurement: %
device class: Battery
state class: Measurement
```

- Create the following number helper. The maximum value (in Watts) can be found in your inverter data sheet.
  A more accurate figure can be obtained by observing the flow chart in the Monitor section of the LuxPower app/portal
  or by inspecting `sensor.lux_battery_flow_live` when the battery is force charging or discharging.

```yaml
name: Battery Rate Max
entity_id: input_number.battery_rate_max
minimum value: 0
maximum value: YOUR_INVERTER_MAXIMUM_CHARGE/DISCHARGE_RATE
unit of measurement: W
```

Thanks to the work of **@brickatius**, the following automations and configurations enable LuxPower inverters to provide **Freeze Charging** and **Freeze Exporting** functionality when Predbat is operating in **Control charge and discharge** mode.

---

**Important:**
The Freeze Charging and Freeze Exporting setup described below relies on a set of carefully designed helpers and automations that work together.
Each component has a specific role in safely entering, maintaining, and exiting Freeze Charging mode.
Removing or skipping any part can lead to missed triggers, stuck AC charging, or incomplete cleanup.
For reliable operation, make sure all helpers and automations in this section are created exactly as described before using Freeze Charging or Freeze Exporting modes.
All of the automations apart from LuxPower HA Startup Reset remain disabled when Predbat is not Freeze Charging.

---

### Freeze Charging

**Note:**
Although LuxPower inverters have the *Charge first / Charge priority* feature, Predbat achieves a similar outcome by directly manipulating AC charge settings. This is why the following implementation is required.

---

 Set up your LuxPower Integration as follows:

- If you have not already done so, set up the blueprint for changing the refresh interval as described in the LuxPython_DEV README.
- In the LUX Refresh Interval automation set the refresh interval to **20 seconds**. Freeze Charging relies on frequent state updates; intervals above 30 seconds may result in delayed or missed AC arbitration.

- In your `apps.yaml` file:

    - Look for `support_charge_freeze` in the inverter section and change `False` to `True`.

    - Uncomment the three lines of the `charge_freeze_service` section so that Predbat turns on `automation.luxpower_freeze_charge` when Freeze Charging starts.

    - Ensure the indentation and alignment match the other service entries.

---

**Helpers**

- Create the following **Freeze Charge Guard** toggle helper and **Solar compare Home** binary sensor helper using the HA user interface.

**Toggle helper**

```yaml
name: Freeze Charge Guard
entity_id: input_boolean.freeze_charge_guard
```

The `freeze_charge_guard` helper acts as a lifecycle gate. It is enabled only when Predbat explicitly requests Freeze Charging and is cleared on exit, watchdog abort, or Home Assistant restart.
All Freeze Charging automations check this guard to prevent unintended operation.

**Binary sensor template helper**¹

```yaml
name: Solar compare Home
entity_id: binary_sensor.solar_compare_home
template options:
  state: >
    {{ 'on' if states('sensor.lux_solar_output_live') | float(0)
         <= states('sensor.lux_home_consumption_live') | float(0)
       else 'off' }}
```

---

**Automations**

- Create the following **Freeze Charge**² and **Freeze Charge Predbat Override** automations.
  These are enabled when Predbat enters Freeze Charging mode and disabled when it exits.

**Note:** The Freeze Charge automation uses `sensor.lux_battery_soc_corrected` as described above.

```yaml
alias: LuxPower Freeze Charge
description: >
  Controls AC charging during Predbat freeze charge mode. Arms and triggers
  freeze subsystems and watchdog via freeze guard.
triggers:
  - entity_id: automation.luxpower_freeze_charge
    from: "off"
    to: "on"
    id: freeze_enabled
    trigger: state
  - entity_id: binary_sensor.solar_compare_home
    to: "on"
    for: "00:00:10"
    id: solar_on
    trigger: state
  - entity_id: binary_sensor.solar_compare_home
    to: "off"
    for: "00:00:10"
    id: solar_off
    trigger: state
conditions:
  - condition: state
    entity_id: input_boolean.predbat_ready
    state: "on"
actions:
    - choose:
      - conditions:
          - condition: trigger
            id: freeze_enabled
        sequence:
          - alias: "FreezeEntry: Enable exit & override automations"
            action: automation.turn_on
            target:
              entity_id:
                - automation.luxpower_freeze_charge_exit
                - automation.luxpower_freeze_charge_predbat_override
          - alias: "FreezeEntry: Arm watchdog"
            action: automation.turn_on
            target:
              entity_id: automation.luxpower_freeze_charge_watchdog
          - alias: "FreezeEntry: Set freeze guard ON (triggers watchdog)"
            action: input_boolean.turn_on
            target:
              entity_id: input_boolean.freeze_charge_guard
          - alias: "FreezeEntry: Set initial SOC charge level"
            action: number.set_value
            target:
              entity_id: number.lux_ac_battery_charge_level
            data:
              value: "{{ states('sensor.lux_battery_soc_corrected') | float(0) }}"
          - alias: "FreezeEntry: Initial AC arbitration"
            choose:
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "on"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "off"
                sequence:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "off"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "on"
                sequence:
                  - action: switch.turn_off
                    target:
                      entity_id: switch.lux_ac_charge_enable
      - conditions:
          - condition: trigger
            id:
              - solar_on
              - solar_off
          - condition: state
            entity_id: input_boolean.freeze_charge_guard
            state: "on"
        sequence:
          - alias: "FreezeSolar: AC arbitration"
            choose:
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "on"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "off"
                sequence:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
              - conditions:
                  - condition: state
                    entity_id: binary_sensor.solar_compare_home
                    state: "off"
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: "on"
                sequence:
                  - action: switch.turn_off
                    target:
                      entity_id: switch.lux_ac_charge_enable
mode: single
```

```yaml
alias: LuxPower Freeze Charge Predbat Override
description: >
  Handles Predbat forcing AC ON during Freeze Charge. Uses template trigger to
  avoid repeated retriggers every few seconds.
triggers:
    - value_template: |
      {{ is_state('switch.lux_ac_charge_enable', 'on')
         and is_state('binary_sensor.solar_compare_home', 'off')
         and is_state('input_boolean.freeze_charge_guard', 'on')
         and is_state('input_boolean.predbat_ready', 'on') }}
    trigger: template
conditions: []
actions:
    - delay: "00:00:10"
    - alias: "Predbat Override: Turn AC OFF due to Solar > Home"
    action: switch.turn_off
    target:
      entity_id: switch.lux_ac_charge_enable
    - alias: "Predbat Override: Log AC override"
    action: system_log.write
    data:
      level: debug
      message: >
        FreezeCharge: Predbat forced AC ON → overridden OFF (Solar=OFF,
        FreezeGuard=ON, PredbatReady=ON)
mode: single
```

---

- Create the **Freeze Charge Exit** automation to cleanly restore inverter state when Freeze Charging ends.

```yaml
alias: LuxPower Freeze Charge Exit
description: Cleanup when Predbat leaves Freeze charging.
triggers:
- entity_id: predbat.status
  trigger: state
conditions:
- condition: state
  entity_id: input_boolean.freeze_charge_guard
  state: "on"
- condition: template
  value_template: |
    {% set new = trigger.to_state.state | default('') %} {{
      new not in ['unknown','unavailable'] and
      not new.startswith('Warn:') and
      not new.startswith('Error:') and
      'Freeze charging' not in new
    }}
actions:
- action: automation.turn_off
  target:
    entity_id:
      - automation.luxpower_freeze_charge
      - automation.luxpower_freeze_charge_predbat_override
      - automation.luxpower_freeze_charge_watchdog

- action: input_boolean.turn_off
  target:
    entity_id: input_boolean.freeze_charge_guard

- choose:
  - conditions:
      - condition: template
        value_template: |
          {{ trigger.to_state.state.startswith('Charging')
             or trigger.to_state.state == 'Hold charging' }}
    sequence:
      - action: switch.turn_on
        target:
          entity_id: switch.lux_ac_charge_enable

  default:
    - action: switch.turn_off
      target:
        entity_id: switch.lux_ac_charge_enable

- choose:
  - conditions:
    - condition: template
      value_template: |
        {{ trigger.to_state.state.startswith('Charging') }}
    sequence:
      - action: number.set_value
        target:
          entity_id: number.lux_ac_battery_charge_level
        data:
          value: "{{ states('number.lux_system_charge_soc_limit') | int(0) }}"

  - conditions:
      - condition: template
        value_template: |
          {{ trigger.to_state.state == 'Hold charging' }}
    sequence:
      - action: number.set_value
        target:
          entity_id: number.lux_ac_battery_charge_level
        data:
          value: >-
            {{ states('number.lux_on_grid_discharge_cut_off_soc') | int(0)
            }}

      - action: automation.turn_off
        target:
          entity_id: automation.luxpower_freeze_charge_exit

mode: single
```

Occasionally, when a Manual Freeze Charge is requested, Predbat may immediately decide that **Hold Charging** is the more appropriate state based on current conditions.
In this case, Freeze Charging automations may remain enabled even though Predbat reports Hold Charging.
The watchdog safely exits Freeze Charging after a short grace period.

- Create the **Freeze Charge Watchdog** automation to handle cases where Manual Freeze Charging immediately transitions to **Hold Charging**.

```yaml
alias: LuxPower Freeze Charge Watchdog
description: >
  Cancels freeze charge if Predbat does not commit to Freeze charging. Triggered
  by freeze guard Boolean; self-disarms after execution.
triggers:
  - entity_id: input_boolean.freeze_charge_guard
    from: 'off'
    to: 'on'
    trigger: state
conditions: []
actions:
  - alias: 'Watchdog: Grace period'
    delay: '00:00:30'
  - alias: 'Watchdog: Abort if no Freeze charging'
    if:
      - condition: template
        value_template: |
          {{ not states('predbat.status').startswith('Freeze charging') }}
    then:
      - alias: 'Watchdog: Trace cancellation'
        action: system_log.write
        data:
          level: warning
          message: >
            Predbat never entered Freeze charging (status="{{
            states('predbat.status') }}") → cancelling freeze
      - alias: 'Watchdog: Disable freeze automations'
        action: automation.turn_off
        target:
          entity_id:
            - automation.luxpower_freeze_charge
            - automation.luxpower_freeze_charge_predbat_override
            - automation.luxpower_freeze_charge_exit
      - alias: 'Watchdog: Reset guard Boolean'
        action: input_boolean.turn_off
        target:
          entity_id: input_boolean.freeze_charge_guard
      - alias: 'Watchdog: AC handling'
        choose:
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status').startswith('Charging')
                     or states('predbat.status') == 'Hold charging' }}
            sequence:
              - if:
                  - condition: state
                    entity_id: switch.lux_ac_charge_enable
                    state: 'off'
                then:
                  - action: switch.turn_on
                    target:
                      entity_id: switch.lux_ac_charge_enable
        default:
          - if:
            - condition: state
              entity_id: switch.lux_ac_charge_enable
              state: "on"
            then:
              - action: switch.turn_off
                target:
                  entity_id: switch.lux_ac_charge_enable
      - alias: 'Watchdog: Restore SOC limits'
        choose:
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status').startswith('Charging') }}
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.lux_ac_battery_charge_level
                data:
                  value: '{{ states(''number.lux_system_charge_soc_limit'') | int(0) }}'
          - conditions:
              - condition: template
                value_template: |
                  {{ states('predbat.status') == 'Hold charging' }}
            sequence:
              - action: number.set_value
                target:
                  entity_id: number.lux_ac_battery_charge_level
                data:
                  value: >-
                    {{ states('number.lux_on_grid_discharge_cut_off_soc') |
                    int(0) }}
      - alias: 'Watchdog: Disarm self'
        action: automation.turn_off
        target:
          entity_id: automation.luxpower_freeze_charge_watchdog
mode: single
```

**Enable Freeze Charging**

- Ensure **`switch.predbat_set_charge_freeze`** is turned On. Note that as this is an expert mode option, Predbat's [Expert Mode](customisation.md#expert-mode) must be turned on first.

After Predbat recomputes, you may see some light grey **FrzChrg** slots in the state column of the plan.
To disable Freeze Charging simply turn the switch Off. Predbat will no longer schedule any FrzChrg slots.

---

### Freeze Exporting

If you have a LuxPower inverter with the **Charge Last** feature, enable the Predbat `discharge_freeze_service`.

**Note**
Freeze Exporting requires fewer supporting automations than Freeze Charging, as it relies primarily on inverter-side behaviour. No additional watchdog or guard logic is required.

In your `apps.yaml` file:

- Look for `support_discharge_freeze` in the inverter section and change `False` to `True`
    - Uncomment the last two lines of the `discharge_stop_service` section so Predbat turns `switch.lux_charge_last` off when Freeze exporting stops.
    - Uncomment the three lines of the `discharge_freeze_service` section so that Predbat turns on the LuxPower Charge Last switch.
    - Ensure the indentation and alignment match the other service entries.

**Enable Freeze Exporting**

- Ensure **`switch.predbat_set_export_freeze`** is turned On.

After Predbat recomputes, you may see some dark grey **FrzExp** slots in the state column of the plan. To disable Freeze Exporting simply turn the switch Off. Predbat will no longer schedule any FrzExp slots.

---

### Home Assistant restart recovery

- Create the following toggle helper and automation to ensure the inverter and Predbat return to a known safe state after a Home Assistant restart.
  This automation should be created even if you only set up one of the 'Freeze' services above. It must always be enabled.

```yaml
name: Predbat Ready
entity_id: input_boolean.predbat_ready
```

The `predbat_ready` helper prevents automation actions until LuxPower entities are fully available after startup. Ensure it is On after it has been created.

```yaml
alias: LuxPower HA Startup Reset
description: >
  On Home Assistant restart, wait for LuxPower entities to be available, then
  safely disable freeze charge, override, watchdog, guard boolean, AC/charge and
  charge last switches, and reset discharge current limit. Marks Predbat ready
  only after HA and Lux are stable.
triggers:
  - event: start
    trigger: homeassistant
actions:
  - alias: "StartupReset: Mark Predbat NOT ready"
    target:
      entity_id: input_boolean.predbat_ready
    action: input_boolean.turn_off
  - alias: "StartupReset: Wait for Lux entities"
    wait_template: |
      {{ states('switch.lux_ac_charge_enable') not in ['unknown','unavailable']
         and states('switch.lux_charge_last') not in ['unknown','unavailable']
         and states('switch.lux_force_discharge_enable') not in ['unknown','unavailable']
         and states('number.lux_discharge_current_limit') not in ['unknown','unavailable'] }}
    timeout: "00:02:00"
    continue_on_timeout: true
  - alias: "StartupReset: Disable freeze/override/watchdog"
    target:
      entity_id:
        - automation.luxpower_freeze_charge
        - automation.luxpower_freeze_charge_predbat_override
        - automation.luxpower_freeze_charge_exit
        - automation.luxpower_freeze_charge_watchdog
    action: automation.turn_off
  - alias: "StartupReset: Reset guard boolean"
    target:
      entity_id: input_boolean.freeze_charge_guard
    action: input_boolean.turn_off
  - alias: "StartupReset: Wait for battery voltage to be > 0"
    wait_template: "{{ states('sensor.lux_battery_voltage_live') | float(0) > 0 }}"
    timeout: "00:01:00"
    continue_on_timeout: true
  - alias: "StartupReset: Set discharge current limit from battery_rate_max"
    target:
      entity_id: number.lux_discharge_current_limit
    data:
      value: |
        {{ (states('input_number.battery_rate_max') | float
            / states('sensor.lux_battery_voltage_live') | float(1))
            | round(0) }}
    action: number.set_value
  - alias: "StartupReset: Turn off AC if on"
    if:
      - condition: state
        entity_id: switch.lux_ac_charge_enable
        state: "on"
    then:
      - target:
          entity_id: switch.lux_ac_charge_enable
        action: switch.turn_off
  - alias: "StartupReset: Turn off charge last if on"
    if:
      - condition: state
        entity_id: switch.lux_charge_last
        state: "on"
    then:
      - target:
          entity_id: switch.lux_charge_last
        action: switch.turn_off
  - alias: "StartupReset: Turn off force discharge if on"
    if:
      - condition: state
        entity_id: switch.lux_force_discharge_enable
        state: "on"
    then:
      - target:
          entity_id: switch.lux_force_discharge_enable
        action: switch.turn_off
  - alias: "StartupReset: Final settle delay"
    delay: "00:01:30"
  - alias: "StartupReset: Mark Predbat ready"
    target:
      entity_id: input_boolean.predbat_ready
    action: input_boolean.turn_on
  - alias: "StartupReset: Log completion"
    data:
      level: debug
      message: "StartupReset: cleanup complete, watchdog and guard OFF, Predbat ready"
    action: system_log.write
mode: single
```

---

### Notes

If you do not need to record the binary sensor, you can exclude it from the HA recorder by adding the following to your `configuration.yaml` file: *(HA restart required)*

```yaml
recorder:
  exclude:
    entities:
      - binary_sensor.solar_compare_home
```

While LuxPower inverters cannot exactly replicate Predbat’s native Freeze Charging behaviour, these automations achieve an equivalent outcome.
Any small differences are corrected the next time Predbat recalculates its plan.

### Troubleshooting

If you see recurring Predbat log warnings mentioning `scheduled_charge_enable` every few minutes, and Predbat switches to `Warn` during Freeze Charging when solar generation exceeds house load,
increase the delay in the LuxPower Freeze Predbat Override automation.

- Open the automation and locate the `delay: "00:00:10" entry`
- Increase the delay by a few additional seconds.
- Save the updated automation.
- Confirm that the warnings stop appearing when Freeze Charging is active and solar generation exceeds house load.

## SigEnergy Sigenstor

To integrate your Sigenergy Sigenstor inverter with Predbat, you will need to follow the steps below:

- make sure the inverter is already integrated into Home Assistant. The Predbat configuration has been developed with the [SigEnergy local modbus](https://github.com/TypQxQ/Sigenergy-Local-Modbus) integration (the Python version of the Sigenergy HA integration).
- Copy the template [sigenergy_sigenstor.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_sigenstor.yaml) template over your `apps.yaml`, and edit for your system.

- All the Sigenergy entities referenced in `apps.yaml` and in the automations below need to be enabled for Predbat to use them. The following are disabled by default and will need enabling:

    - sensor.sigen_plant_daily_load_consumption
    - number.sigen_plant_ess_backup_state_of_charge
    - number.sigen_plant_ess_charge_cut_off_state_of_charge
    - number.sigen_plant_ess_discharge_cut_off_state_of_charge
    - number.sigen_plant_ess_max_charging_limit
    - number.sigen_plant_ess_max_discharging_limit
    - sensor.sigen_plant_available_max_active_power
    - select.sigen_plant_remote_ems_control_mode ("Remote EMS Control Mode")
    - number.sigen_plant_grid_import_limitation ("Grid Import Limitation")

    Without **select.sigen_plant_remote_ems_control_mode** the mode automation below can't set the plant's mode.
    With Remote EMS on, the plant is left in a remote mode Predbat never asked for, which can leave the battery charging from solar while the grid supplies the house
    (see [batpred#6357](https://github.com/springfall2008/batpred/issues/6357)). The select is only available while Remote EMS is on, so it shows as unavailable while Remote EMS is off.

    Enabling an entity doesn't re-run the automations below, so after enabling these, turn Remote EMS off and on again (or restart Home Assistant).
    Then check that **select.sigen_plant_remote_ems_control_mode** reads "Maximum Self Consumption" while Predbat is in Demand.

- Turn on **switch.sigen_plant_remote_ems_controlled_by_home_assistant** ("Remote EMS (Controlled by Home Assistant)"). While it is off the plant ignores **select.sigen_plant_remote_ems_control_mode** entirely and runs its own logic,
so none of the mode changes made by the automations below take effect. The cut-off and limit numbers are still obeyed without it, which can make a setup look partly working.

- The following additions are needed to facilitate integration with Predbat and need to be put into Home Assistant's `configuration.yaml` or configured via the HA user interface.
They deliberately have no `initial:` value, so Home Assistant restores their last state on a restart. With `initial:` they are reset on every restart without a state change,
so the automations below don't fire and the plant can be left in a mode, or at a rate limit, that no longer matches what Predbat sees.
Without `initial:`, a new **input_number.charge_rate** / **input_number.discharge_rate** starts at 0 W, which Predbat reads as the battery being held, and which the rate automations below write to the plant on a restart.
On a new install, set each once to your plant's rated charging / discharging power in W.

```yaml
input_select:
  predbat_requested_mode:
    name: "Predbat Requested Mode"
    options:
      - "Demand"
      - "Charging"
      - "Freeze Charging"
      - "Discharging"
      - "Freeze Discharging"
    icon: mdi:battery-unknown

input_number:
  charge_rate:
    name: Battery charge rate
    min: 0
    max: 20000
    step: 1
    mode: box
    unit_of_measurement: W

  discharge_rate:
    name: Battery discharge rate
    min: 0
    max: 20000
    step: 1
    mode: box
    unit_of_measurement: W
```

Add the following automations to `automations.yaml` (or configure via the UI):

```yaml
- id: predbat_requested_mode_action
  alias: "Predbat Requested Mode Action"
  description: "Acts as a mapper for the input_select.predbat_requested_mode to the select.sigen_plant_remote_ems_control_mode"
  mode: restart
  triggers:
    - trigger: state
      entity_id:
        - input_select.predbat_requested_mode
    # Re-apply the mode after a Home Assistant restart, and when Remote EMS is switched back on (by you,
    # or after another service turned it off), as the plant may be in a different mode by then.
    # Without the restart trigger, a restart at the end of a force export can leave the plant on
    # "Command Discharging" if Predbat already wants "Demand": Predbat sees nothing to change, writes
    # nothing, and the battery keeps exporting past its target.
    - trigger: homeassistant
      event: start
    - trigger: state
      entity_id:
        - switch.sigen_plant_remote_ems_controlled_by_home_assistant
      from: "off"
      to: "on"
  conditions: []
  actions:
    # After a restart, give the Sigenergy integration time to load before writing to it
    - wait_template: >-
        {{ states('select.sigen_plant_remote_ems_control_mode') not in ['unknown', 'unavailable']
           and states('sensor.sigen_plant_battery_state_of_charge') | is_number }}
      timeout: "00:05:00"
      continue_on_timeout: true
    # continue_on_error: if the select can't be written (for example it is unavailable because
    # Remote EMS is off), still reset the cut-offs and the import limit below.
    - action: select.select_option
      continue_on_error: true
      metadata: {}
      target:
        entity_id: select.sigen_plant_remote_ems_control_mode
      data:
        # Rendered as a single Jinja expression (not a folded if/elif block) so there's no
        # embedded literal newline/whitespace in the result - select.select_option requires an
        # exact match against the target entity's options list.
        option: >-
          {{ "Maximum Self Consumption" if is_state('input_select.predbat_requested_mode', "Demand")
             else "Command Charging (PV First)" if is_state('input_select.predbat_requested_mode', "Charging")
             else "Maximum Self Consumption" if is_state('input_select.predbat_requested_mode', "Freeze Charging")
             else "Command Discharging (PV First)" if is_state('input_select.predbat_requested_mode', "Discharging")
             else "Maximum Self Consumption" }}
    - choose:
        # Freeze Charging
        # Docs:
        #  Freeze charging - The battery is charging but the current battery level (SoC) is frozen (held). Think of it
        #  as a charge to the current battery level. The grid or solar covers any house load. If there is a shortfall of
        #  Solar power to meet house load, the excess house load is met from grid import, but if there is excess Solar
        #  power above the house load, the excess solar will be used to charge the battery
        # In Sigenergy, this is effectively "self consumption" mode with discharging prohibited
        #
        # discharge_cut_off_state_of_charge is pinned once here, to current SoC minus a small
        # margin, not a hardcoded value and not continuously re-pinned. Sigenergy has confirmed a
        # firmware bug: if this is set above current SoC, the inverter actively imports from grid
        # to reach it - even if grid_import_limitation is set to 0 - so the target must never sit
        # above SoC. Setting it once, fixed, is what actually implements "frozen": any real deficit
        # against that fixed point (house load, or even the inverter's own standby losses) gets
        # corrected by grid import back up to the target, rather than the target chasing SoC
        # downward and never enforcing anything. The small margin exists only to stop ordinary
        # sensor-reading noise around the target from triggering a real (if tiny) grid import to
        # "correct" a fluctuation that was never a real deficit - see the note after this
        # automation for the full reasoning.
        - conditions:
            - condition: state
              entity_id: input_select.predbat_requested_mode
              state: "Freeze Charging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 100
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data_template:
                # If SoC can't be read this falls back to 0 (no discharge block) - never to a high
                # value, which would trigger the forced-import bug described above
                value: "{{ [(states('sensor.sigen_plant_battery_state_of_charge') | float(0)) - 0.25, 0] | max }}"
        # grid_import_limitation is deliberately not set to 0 in either freeze mode - see the note
        # after these automations.
        # Freeze Discharging
        # Docs:
        #  Freeze exporting (mapped to Freeze Discharging in sigenergy_sigenstor.yaml) - The battery is in demand mode,
        #  but with charging disabled. The battery or solar covers the house load. As charging is disabled, if there is
        #  excess solar generated, the current SoC level will be held and the excess solar will be exported. If there is
        #  a shortfall of generated solar power to meet the house load, the battery will discharge to meet the extra load.
        # In Sigenergy, this is effectively "self consumption" mode with charging prohibited
        #
        # charge_cut_off_state_of_charge is left as a simple hardcoded 0 here, unlike the
        # discharge cut-off above. A mirrored bug (SoC above charge_cut_off forcing extra
        # discharge/export) was considered - 0 is always below current SoC by the same
        # structural shape as the confirmed discharge-side bug - but it was never
        # vendor-confirmed, and 0 has been in real use across the wider community template
        # for months without anyone reporting the kind of dramatic, easily-noticed symptom
        # a real mirrored bug would produce. Kept simple rather than adding unproven complexity.
        - conditions:
            - condition: state
              entity_id: input_select.predbat_requested_mode
              state: "Freeze Discharging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 0
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data:
                value: 0
        # Any other mode: clear the freeze cut-offs and restore the import limit
        - conditions:
          - condition: not
            conditions:
              - condition: state
                entity_id: input_select.predbat_requested_mode
                state: "Freeze Charging"
              - condition: state
                entity_id: input_select.predbat_requested_mode
                state: "Freeze Discharging"
          sequence:
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_charge_cut_off_state_of_charge
              data:
                value: 100
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_ess_discharge_cut_off_state_of_charge
              data:
                value: 0
            - action: number.set_value
              target:
                entity_id: number.sigen_plant_grid_import_limitation
              data:
                value: 100

- id: automation_sigen_ess_max_charging_limit_input_number_action
  alias: Predbat max charging limit action
  description: Mapper from input_number.charge_rate to number sigen_plant_ess_max_charging_limit
  triggers:
  - trigger: state
    entity_id: input_number.charge_rate
  # Re-apply the limit after a Home Assistant restart, and when Remote EMS is switched back on, as for
  # the mode automation above. Otherwise a write lost to a restart, or a limit another service changed
  # while Remote EMS was off, is never corrected, because Predbat sees the input number already at
  # the value it wants
  - trigger: homeassistant
    event: start
  - trigger: state
    entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
    from: "off"
    to: "on"
  conditions:
  # Skip quietly, rather than fail with a template error, while the input number is briefly
  # unavailable. A real 0 W rate (Predbat holding the battery) is re-applied like any other
  - condition: template
    value_template: "{{ states('input_number.charge_rate') | is_number }}"
  actions:
  # After a restart, give the Sigenergy integration time to load; give up rather than write to an unavailable entity
  - wait_template: "{{ states('number.sigen_plant_ess_max_charging_limit') not in ['unknown', 'unavailable'] }}"
    timeout: "00:05:00"
    continue_on_timeout: false
  - action: number.set_value
    target:
      entity_id: number.sigen_plant_ess_max_charging_limit
    data:
      # The plant-level rated power caps the request; if that sensor is briefly unavailable the
      # 99 fallback means no cap, rather than a template error and no write at all
      value: '{{ [(states(''input_number.charge_rate'') | float / 1000) | round(2),
        states(''sensor.sigen_plant_ess_rated_charging_power'') | float(99)] | min}}'
  # restart, so a rate change that arrives during the wait replaces the one waiting
  mode: restart

- id: automation_sigen_ess_max_discharging_limit_input_number_action
  alias: Predbat max discharging limit action
  description: Mapper from input_number.discharge_rate to number.sigen_plant_ess_max_discharging_limit
  triggers:
  - trigger: state
    entity_id: input_number.discharge_rate
  - trigger: homeassistant
    event: start
  - trigger: state
    entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
    from: "off"
    to: "on"
  conditions:
  - condition: template
    value_template: "{{ states('input_number.discharge_rate') | is_number }}"
  actions:
  - wait_template: "{{ states('number.sigen_plant_ess_max_discharging_limit') not in ['unknown', 'unavailable'] }}"
    timeout: "00:05:00"
    continue_on_timeout: false
  - action: number.set_value
    target:
      entity_id: number.sigen_plant_ess_max_discharging_limit
    data:
      value: '{{ [(states(''input_number.discharge_rate'') | float / 1000) | round(2),
        states(''sensor.sigen_plant_ess_rated_discharging_power'') | float(99)] | min}}'
  mode: restart
```

*Note:* The rate automations cap the requested rate at the **plant**-level rated power, **sensor.sigen_plant_ess_rated_charging_power** and **sensor.sigen_plant_ess_rated_discharging_power**,
which match the plant-level limits being written (the template's `battery_rate_max` uses the same plant-level discharging sensor). Per-inverter versions, where your integration creates them, are named without the "-ing"
(e.g. sensor.sigen_inverter_ess_rated_charge_power); earlier versions of this page mixed the two spellings, giving entity names that don't exist.
Make sure both are enabled: if one is missing or disabled the automation runs without a cap. If you don't have sensor.sigen_plant_daily_load_consumption,
look for sensor.sigen_plant_daily_consumed_energy (the name earlier versions of this page used) and use that in `apps.yaml` instead.

*Note:* If you rename **input_number.charge_rate** / **input_number.discharge_rate**, change them in `apps.yaml` **and** in the triggers and templates of the rate automations.
If the two disagree the automations never fire, and nothing reports it: the plant simply stays at whatever limit it last had, so Predbat's rate changes (including setting a rate of 0 to hold the battery) never reach the inverter.

*Note:* Predbat has no reserve it can set on a Sigenergy, so it holds **set_reserve_min** with the discharge rate instead: whenever it is not charging or force exporting and the battery is within 1% of the reserve,
Predbat sets **input_number.discharge_rate** to 0 and the house is supplied from the grid. Solar can still charge the battery (except during Freeze Exporting, which stops charging), and the discharge rate goes back to maximum once the SoC is more than 2% above the reserve.
The SoC is only checked every 5 minutes, so with a large house load the battery can still go a little below the reserve before the hold starts.
Predbat only does this while it controls the charge or export windows, not in Monitor or Control SOC only mode. It relies on the discharge rate automation above. Without it the plant's own self-consumption carries on running the house from the battery down to **number.sigen_plant_ess_discharge_cut_off_state_of_charge** (see [batpred#5358](https://github.com/springfall2008/batpred/issues/5358)).

*Important:* Depending upon your electricity supply, you may need to change where **number.sigen_plant_grid_import_limitation** is set to 100 in the first automation to any lower import limit that your electricity supplier may have imposed,
e.g. 18kW roughly corresponds to an 80A supply.

*Important:* Earlier versions of this page set **grid_import_limitation** to 0 in both freeze modes. That is no longer recommended (see [batpred#4911](https://github.com/springfall2008/batpred/issues/4911)): the freeze is
enforced by the charge and discharge cut-offs, not by the import limit, and a 0kW import limit contradicts Freeze Charging's own definition (house load beyond solar is met from the grid).
It also stalls a Sigenergy EV charger (EVAC/EVDC) behind the plant's CT clamp, which the plant throttles to the import limit - and one of the times Predbat uses Freeze Charging is to hold the battery while the car charges.
If you are updating from the older automation, set **number.sigen_plant_grid_import_limitation** back to your supply limit once, as a freeze mode may have left it at 0.

*Important:* Sigenergy have confirmed this is a known firmware bug on their side (not a Predbat or integration issue): even if **grid_import_limitation** is set to 0kW, the inverter will still import from the grid to charge the battery if the current SoC is below **discharge_cut_off_state_of_charge**. In practice this has been observed importing several kW, not just a trickle, when the gap between SoC and the cut-off is large - continuing unattended until the target is reached. **grid_import_limitation** is therefore not a reliable backstop against this: the fix is keeping **discharge_cut_off_state_of_charge** pinned so it's never above current SoC, as the automation above does.

The pin is set once, when Freeze Charging starts, rather than continuously updated as SoC changes - and this matters, not just as a simplification. "Frozen" means holding a fixed point; if the target itself kept moving to track live SoC, any downward drift (from real losses or otherwise) would just relocate the target to wherever the battery ended up, with nothing ever correcting it back. A fixed target is what makes the correction mechanism (the same import behaviour that caused the original bug) actually useful: it holds the line against any real deficit, including the inverter's own standby losses, not just customer load. The small margin (0.25 percentage points) below the pinned value exists to cover possible imprecision in that one reading - not ongoing noise tolerance, since the pin is fixed rather than re-sampled, so only the single initial reading matters. (The pin is also re-taken if the automation re-runs during Freeze Charging - after a Home Assistant restart, or when Remote EMS is switched back on - which is a rare, one-off reset rather than continuous tracking.) It still matters because the underlying mechanism only ever corrects one way: a reading that's a hair low at the moment of pinning would cost a real, if tiny, import to "correct" a gap that was never really there, while a reading that's a hair high costs nothing - so even a one-off imprecise read isn't self-cancelling without some margin.

The margin is clamped at 0 (`[value, 0] | max`) rather than allowed to go negative. This isn't just tidiness: `discharge_cut_off_state_of_charge` is an unsigned 16-bit Modbus register on the wire, and the integration's own write encoding has no guard against a negative value - it would silently wrap around into a huge, nonsensical raw value rather than being rejected. At very low SoC (below the margin) an unclamped template could produce exactly that.

See [batpred#4375](https://github.com/springfall2008/batpred/issues/4375) and the wider [Sigenergy setup discussion](https://github.com/springfall2008/batpred/issues/2077) for the full investigation, including a more advanced (currently experimental, untested) variant that ratchets the target up in response to confirmed solar surplus over each period rather than using a fixed one-off value.

*Optional:* other services that control the plant can turn **switch.sigen_plant_remote_ems_controlled_by_home_assistant** off and not turn it back on. On one user's system this happened after an Axle VPP event,
and again after connecting a cloud service to the Sigenergy account, with nothing in Home Assistant recording why. While it is off the plant ignores Predbat's mode changes (on that occasion for 7 hours,
running the battery empty overnight). This watchdog notifies you and turns it back on, and the mode and rate automations above then re-apply Predbat's current mode and limits.
Note that it will also undo a deliberate switch-off - disable the watchdog first if you want Remote EMS off for a while.

```yaml
- id: predbat_sigenergy_remote_ems_watchdog
  alias: "Predbat Sigenergy Remote EMS Watchdog"
  description: "Turn Remote EMS back on if something else has turned it off"
  mode: single
  triggers:
    - trigger: time_pattern
      minutes: /30
  conditions:
    - condition: state
      entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
      state: "off"
    # If you take part in Axle VPP events through Predbat's Axle integration, uncomment this so the
    # watchdog doesn't take control back from Axle in the middle of an event. The entity exists only
    # when that integration is enabled (change "predbat" if you use a different prefix); with it
    # missing, the condition never passes and the watchdog never runs:
    # - condition: state
    #   entity_id: binary_sensor.predbat_axle_event
    #   state: "off"
  actions:
    - action: persistent_notification.create
      data:
        notification_id: sigenergy_remote_ems_watchdog
        title: Sigenergy not in Remote EMS mode
        message: "Remote EMS was off at {{ now().strftime('%H:%M') }} - turning it back on."
    - action: switch.turn_on
      target:
        entity_id: switch.sigen_plant_remote_ems_controlled_by_home_assistant
```

## Sigenergy Cloud

**Experimental**

Predbat has a built-in Sigenergy Cloud integration that connects directly to the Sigenergy OpenAPI and MQTT broker — no local Home Assistant integration is required.
It publishes all necessary sensor entities itself and can automatically configure Predbat to use them.

See the [Components - Sigenergy Cloud](components.md#sigenergy-cloud-api-sigenergy) documentation for full configuration options.

*Note:* the reserve hold described for local Sigenergy setups above does not apply to Sigenergy Cloud. On Sigenergy Cloud, a zero discharge rate stops the battery charging as well, so a hold at the reserve would also stop solar from topping the battery up.
With Sigenergy Cloud, Predbat's **set_reserve_min** is only a floor in the plan, and in Demand the plant can still run the battery down to its own discharge cut-off (see [batpred#5358](https://github.com/springfall2008/batpred/issues/5358)).

### Obtaining Sigenergy Cloud API credentials

1. Log in to the [Sigenergy Developer Portal](https://developer.sigencloud.com).

2. Create a new application (if you do not already have one):
   - Give it a descriptive name, e.g. *PredBat home battery prediction*
   - Make sure you tick **VPP Mode** — this is required for Predbat to send charge and discharge commands

3. Submit the application for approval. Approval may take a few days.

4. Once approved, go to **Dashboard → (your application) → Settings**.

5. Copy the **App Key** shown on the settings page.

6. Click **Reset** next to App Secret and copy the secret that is displayed.
   **Save it immediately** — it will not be shown again.

7. Go to **Data Subscription → MQTT Certificates** (expand the section).

8. Download all three certificate files:
   - **CA Certificate** (`.pem`)
   - **Client Certificate** (`.pem`)
   - **Client Key** (`.key` or `.pem`)

### Storing credentials in secrets.yaml

The certificate files contain multi-line PEM text. YAML supports multi-line strings with the `|` (literal block scalar) syntax — each line of the certificate must be indented consistently below the key name.

Add the following to your `secrets.yaml`:

```yaml
sigenergy_app_key: "your-app-key-here"
sigenergy_app_secret: "your-app-secret-here"

sigenergy_ca_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_pem: |
  -----BEGIN CERTIFICATE-----
  ... note entire key must be indented 2 spaces
  -----END CERTIFICATE-----

sigenergy_client_key: |
  -----BEGIN RSA PRIVATE KEY-----
  ... note entire key must be indented 2 spaces
  -----END RSA PRIVATE KEY-----
```

### Configuring apps.yaml

Copy the template [sigenergy_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_cloud.yaml) over your `apps.yaml` and configure the Sigenergy Cloud component section:

```yaml
  sigenergy_app_key: !secret sigenergy_app_key
  sigenergy_app_secret: !secret sigenergy_app_secret
  sigenergy_ca_pem: !secret sigenergy_ca_pem
  sigenergy_client_pem: !secret sigenergy_client_pem
  sigenergy_client_key: !secret sigenergy_client_key
  sigenergy_automatic: true
  sigenergy_system_id:
    - "YOUR_SYSTEM_ID"
```

You must set at least one system ID as it is required to onboard your system.
The System ID can be found in the **SigEnergy app** under **Settings → System Settings → About → System ID**. Tap the System ID to copy it to the clipboard.

With `sigenergy_automatic: true`, Predbat will wire all sensor and control entities automatically — no manual `apps.yaml` sensor configuration is needed.

### First run — onboarding approval

The first time Predbat starts with the Sigenergy Cloud integration enabled, Sigenergy sends an **onboarding approval email** to the account holder.
You must click the approval link in that email before Predbat can subscribe to live data from the MQTT broker.
Once approved, the authorisation persists and no further action is required.

Until the request is approved, `sensor.predbat_sigenergy_<slug>_onboard_status` reads `pending_approval`; it reads `active` once Predbat controls the system.
If the system is ever offboarded, for example with the offboard switch below or by removing and re-adding the Sigenergy connection, Sigenergy removes Predbat's access.
Predbat then requests access again on its next start, the sensor reads `pending_approval`, and the account holder must approve the new request before Predbat can read or control the system.

### Temporarily returning control to the Sigenergy app

While your system is in VPP mode, the native Sigenergy app cannot send its own schedule or mode commands.
To temporarily hand control back, turn on the Predbat **Read-only** switch:

```text
switch.predbat_set_read_only
```

When read-only mode is enabled, Predbat switches the inverter back to **Maximise Self-Consumption** (self-use) mode, which restores full control in the Sigenergy app.
Turn read-only mode back **off** and Predbat will automatically switch the inverter back to VPP mode on the next cycle.

### Offboarding — leaving Predbat VPP entirely

If you want to stop using Predbat's cloud integration altogether, flip the per-system **Offboard** toggle in Home Assistant:

```text
switch.predbat_sigenergy_<slug>_offboard
```

Turning this switch **on** calls the Sigenergy offboard API, which removes the system from VPP and exits VPP mode automatically.
Predbat will not attempt to re-onboard or re-enter VPP mode while this switch remains on.

**Note:** If you later want Predbat to resume control, turn the offboard switch back **off** — but be aware that re-onboarding will require a new approval from Sigenergy (another approval email to the account holder).

## Sofar Inverters

- Hardware - [sofar2mqtt EPS board](https://www.instructables.com/Sofar2mqtt-Remote-Control-for-Sofar-Solar-Inverter/) - Relatively easy to solder and flash, or can be bought pre-made.

- Software - [Sofar MQTT integration](https://github.com/cmcgerty/Sofar2mqtt) - MQTT integration

- Home Assistant configuration - [sofar_inverter.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar_inverter.yaml) (in templates directory),
  defines the custom HA entities and should be added to HA's `configuration.yaml`. This is the default Sofar HA configuration with a couple of additional inputs to support battery capacity.

- Predbat configuration - [sofar.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar.yaml) template for Predbat (in templates directory).
  This file should be copied over the top of your `apps.yaml` and edited for your installation

- Please note that the inverter needs to be put into "Passive Mode" for the sofar2mqtt to control the inverter.

- This integration has various limitations, it can charge and discharge the battery but does not have finer control over reserve and target SoC%

- Note: You will need to change the min reserve in Home Assistant to match your minimum battery level (**input_number.predbat_set_reserve_min**).

Please see this ticket in Github for ongoing discussions: <https://github.com/springfall2008/batpred/issues/395>

### Sofar HYD with Solarman Modbus

A Sofar HYD inverter can also be read and controlled locally over Modbus with the [Solarman integration](https://github.com/davidrapan/ha-solarman), using inverter type `SFMB`.

- Predbat configuration - [sofar_modbus.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar_modbus.yaml) template for Predbat (in templates directory).
  Copy it over the top of your `apps.yaml` and change the sensor names to match your installation
- Predbat starts and stops charges and discharges by triggering three Home Assistant automations that switch the inverter's passive mode:
  `automation.sofar_passive_force_charge`, `automation.sofar_passive_force_discharge` and `automation.sofar_passive_self_use` (used to stop both).
  You need to create these automations yourself; the Solarman integration's Sofar HYD definition file, linked from the template, has examples
- As with the MQTT route, Predbat cannot set a target or reserve SoC on the inverter, so it turns charging and discharging on and off itself, and `charge_limit` and `reserve` are fixed values in the template

## SolarEdge Inverters

- Please copy the template <https://github.com/springfall2008/batpred/blob/main/templates/solaredge.yaml> over the top of your `apps.yaml` and modify it for your system

- The default entity name prefix for the integration is 'solaredge' but if you have changed this on installation then you will need to amend the `apps.yaml` template and the template sensors to match your new prefix

- Ensure that **number.solaredge_i1_storage_command_timeout** is set to a reasonably high value e.g. 3600 seconds to avoid the commands issued being cancelled

- Power Control Options, as well as Enable Battery Control, must be enabled in the Solaredge Modbus Multi integration configuration,
  and **switch.solaredge_i1_advanced_power_control** must be on.

- For **pv_today**, **pv_power** and **load_power** sensors to work you need to create these as a template entities within your Home Assistant `configuration.yaml`.
  These sensors are not critical so you can just comment them out in `apps.yaml` if you can't get them to work:

```yaml
template:
  - sensor:
    - name: "Solar Panel Production W"
      unique_id: solar_panel_production_w
      unit_of_measurement: "W"
      icon: mdi:solar-power
      state: >
        {% set i1_dc_power = states('sensor.solaredge_i1_dc_power') | float(0) %}
        {% set b1_dc_power = states('sensor.solaredge_b1_dc_power') | float(0) %}
        {% if (i1_dc_power + b1_dc_power <= 0) %}
          0
        {% else %}
          {{ (i1_dc_power + b1_dc_power) }}
        {% endif %}
      availability: >
        {{ states('sensor.solaredge_i1_dc_power') | is_number and states('sensor.solaredge_b1_dc_power') | is_number }}

    - name: "Solar House Consumption W"
      unique_id: solar_house_consumption_w
      unit_of_measurement: "W"
      icon: mdi:home
      state: >
        {% set i1_ac_power = states('sensor.solaredge_i1_ac_power') | float(0) %}
        {% set m1_ac_power = states('sensor.solaredge_m1_ac_power') | float(0) %}
        {% if (i1_ac_power - m1_ac_power <= 0) %}
          0
        {% else %}
          {{ (i1_ac_power - m1_ac_power) }}
        {% endif %}
      availability: >
        {{ states('sensor.solaredge_i1_ac_power') | is_number and states('sensor.solaredge_m1_ac_power') | is_number }}

  - sensor:
    - platform: integration
      source: sensor.solar_panel_production_w
      method: left
      unit_prefix: k
      name: solar_panel_production_kwh

  - sensor:
    - platform: integration
      source: sensor.solar_house_consumption_w
      method: left
      unit_prefix: k
      name: solar_house_consumption_kwh
```text

If you have multiple batteries connected to your SolarEdge inverter and are using the SolarEdge Modbus Multi integration, this enumerates the multiple batteries as b1, b2, b3, etc with separate entities per battery.

You will need to make a number of changes to the solaredge `apps.yaml`, replacing the following entries:

```yaml
  battery_rate_max:
    - sensor.calc_power_batteries_max_charge_power # maximum charge power of all the batteries
  battery_power:
    - sensor.calc_power_batteries_dc_power
  soc_percent:
    - sensor.calc_battery_all_state # average SoC of the batteries
  soc_max:
    - sensor.calc_battery_total_capacity # combined kWh maximum value of all the batteries
  soc_kw:
    - sensor.calc_battery_current_capacity
```

- Set charge_rate and discharge_rate to the SolarEdge inverter values, e.g. 5000

- And add the following additional template sensors to `configuration.yaml` after the existing 'template:' line (from the earlier template sensor definitions):

```yaml
  - sensor:
    # Template sensor for Max Battery Charge rate
    # This is the sum of all three batteries charge rate as the max charge rate can be higher than inverter capacity (e.g. 8k) when charging from AC+Solar
    # Returns 5000W as the minimum max value, the single battery charge/discharge limit to ensure at least one battery can always be charged if one or more batteries have 'gone offline' to modbus
    # Remove all 'B3' entries if you only have two batteries, or follow the same pattern for adding 'B4', etc if you have more than 3 batteries
    - name: "Calc Power - Batteries Max Charge Power"
      unique_id: calc_power_batteries_max_charge_power
      unit_of_measurement: "W"
      device_class: "power"
      state_class: "measurement"
      state: >
        {% set myB1 = float(states('sensor.solaredge_b1_max_charge_power'),0) %}
        {% set myB2 = float(states('sensor.solaredge_b2_max_charge_power'),0) %}
        {% set myB3 = float(states('sensor.solaredge_b3_max_charge_power'),0) %}
        {% set myValue = ((myB1 + myB2 + myB3)) | int %}
        {{ (myValue if (myValue) > 5000 else 5000) }}

    # Calculate Total Battery Power Value
    - name: "Calc Power - Batteries DC Power"
      unique_id: calc_power_batteries_dc_power
      unit_of_measurement: "W"
      device_class: "power"
      state_class: "measurement"
      state: >
        {% set myB1 = float(states('sensor.solaredge_b1_dc_power'),0) %}
        {% set myB2 = float(states('sensor.solaredge_b2_dc_power'),0) %}
        {% set myB3 = float(states('sensor.solaredge_b3_dc_power'),0) %}
        {% set myValue = ((myB1 + myB2 + myB3)) %}
        {{ myValue }}

    # Average state of charge across the batteries
    - name: "Calc Battery All State"
      unique_id: calc_battery_all_state
      unit_of_measurement: "%"
      state: >
        {% set myB1 = float(states('sensor.solaredge_b1_state_of_energy'),0) %}
        {% set myB2 = float(states('sensor.solaredge_b2_state_of_energy'),0) %}
        {% set myB3 = float(states('sensor.solaredge_b3_state_of_energy'),0) %}
        {% set myValue = ((myB1 + myB2 + myB3) / 3) | round(0) %}
        {{ myValue }}

    # Total Energy Stored in the Batteries
    - name: "Calc Battery Total Capacity"
      unique_id: calc_battery_total_capacity
      unit_of_measurement: kWh
      state: >
        {% set myB1 = float(states('sensor.solaredge_b1_maximum_energy'),0) %}
        {% set myB2 = float(states('sensor.solaredge_b2_maximum_energy'),0) %}
        {% set myB3 = float(states('sensor.solaredge_b3_maximum_energy'),0) %}
        {% set myValue = ((myB1 + myB2 + myB3)) %}
        {{ myValue }}

    # Current Energy Stored in the Batteries
    - name: "Calc Battery Current Capacity"
      unique_id: calc_battery_current_capacity
      unit_of_measurement: kWh
      state: >
        {% set myValue = (float(states('sensor.calc_battery_all_state'),0) / 100) * float(states('sensor.calc_battery_total_capacity'),0) %}
        {{ myValue }}
```

## Solax Cloud

**Experimental**

- Predbat now has a built-in Solax cloud integration.

See the components documentation for details [Components - Solax cloud](components.md#solax-cloud-api-solax)

## Solax Gen4+ Inverters

The Predbat Solax configuration can either either use the Mode1 remote control or the newer Mode8 option. Both should work with the SolaX Gen 4, 5 or 6 inverters.  Thanks @TCWORLD for this configuration.

- Please copy the template <https://github.com/springfall2008/batpred/blob/main/templates/solax_sx4.yaml> over the top of your `apps.yaml`, and modify it for your system and the work mode that your inverter is set to
- Install and configure the Solax Modbus integration in Home Assistant and confirm that it is connected to your inverter
- The regular expressions in the custom SX4+ `apps.yaml` should auto-match to the entity names provided by your Solax Modbus integration, but do double-check that they do
- To use Mode 1 remote control, create and save the following automation script (Settings/Automations/Scripts) which will act as the interface between Predbat and the Solax Modbus integration.<BR>
  You can change the limits for the power field if you have a larger inverter, it doesn't matter if this limit is larger than the inverter can handle as the value gets clipped to the inverter limits by the Solax Modbus integration.<BR>
  You may need to amend the 'solax_' prefixes on the entity names that this script sets if your Modbus integration has slightly different entity names (e.g. 'solaxmodbus_' or 'solax_inverter_'):

```yaml
alias: SolaX Remote Control
description: ""
fields:
  power:
    selector:
      number:
        min: 0
        max: 6600
    default: 0
  operation:
    selector:
      select:
        multiple: false
        options:
          - Disabled
          - Force Charge
          - Force Discharge
          - Freeze Charge
          - Freeze Discharge
    default: Disabled
    required: false
  duration:
    selector:
      number:
        min: 300
        max: 86400
    default: 28800
    required: false
sequence:
  - variables:
      defaultPower: "{{ 200 }}"
      mode: |-
        {% set map = {
           'Disabled': 'Disabled',
           'Force Charge': 'Enabled Battery Control',
           'Force Discharge': 'Enabled Battery Control',
           'Freeze Charge': 'Enabled No Discharge',
           'Freeze Discharge': 'Enabled Feedin Priority'} %}
        {{ map.get( operation, 'Disabled' ) }}
      activeP: >-
        {% set chargePower = (power | int(defaultPower)) if power is defined else
        defaultPower %}

        {% set dischargePower = (0 - chargePower) %}

        {% set map = {
           'Disabled': 0,
           'Force Charge': chargePower,
           'Force Discharge': dischargePower,
           'Freeze Charge': 0,
           'Freeze Discharge': 0} %}
        {{ map.get( operation, 0 ) }}
  - action: number.set_value
    data:
      value: "{{ activeP }}"
    target:
      entity_id: number.solax_remotecontrol_active_power
  - action: number.set_value
    data:
      value: "60"
    target:
      entity_id: number.solax_remotecontrol_duration
  - action: number.set_value
    data:
      value: "{{ duration if duration is defined else 28800 }}"
    target:
      entity_id: number.solax_remotecontrol_autorepeat_duration
  - action: select.select_option
    data:
      option: "{{ mode if mode is defined else Disabled }}"
    target:
      entity_id: select.solax_remotecontrol_power_control
  - action: button.press
    data: {}
    target:
      entity_id: button.solax_remotecontrol_trigger
mode: queued
max: 10
```

- To use Mode 1 remote control, ensure the following entities are enabled:

    - number.solax_remotecontrol_active_power
    - number.solax_remotecontrol_duration
    - number.solax_remotecontrol_autorepeat_duration
    - select.solax_remotecontrol_power_control
    - button.solax_remotecontrol_trigger

- To use Mode 8 power control API (Gen 4 or newer inverter) which has direct control over the battery charge/discharge rate, and can directly set the battery (dis)charge rate without limiting any PV generation,
  create and save the following automation script (Settings/Automations/Scripts) which will act as the interface between Predbat and the Solax Modbus integration.<BR>
  In the script, change 'maxPvPower: "{{ 12000 }}"' to a value larger than your PV array size so the script doesn't limit PV generation.<BR>
  Change 'max: 6600' - to a value larger than the maximum charge/discharge power for your battery (doesn't matter if higher).<BR>
  Note: Mode8 requires version 2025.10.7 or newer of the SolaX Modbus integration as there are some necessary Mode 8 improvements added:

```yaml
alias: SolaX Remote Control (Mode 8)
description: ""
fields:
  power:
    selector:
      number:
        min: 0
        max: 6600
    default: 0
  operation:
    selector:
      select:
        multiple: false
        options:
          - Disabled
          - Force Charge
          - Force Discharge
          - Freeze Charge
          - Freeze Discharge
    default: Disabled
    required: false
  duration:
    selector:
      number:
        min: 60
        max: 86400
    default: 28800
sequence:
  - variables:
      maxPvPower: "{{ 12000 }}"
      defaultPower: "{{ 200 }}"
      mode: |-
        {% set map = {
           'Disabled': 'Disabled',
           'Force Charge': 'Mode 8 - PV and BAT control - Duration',
           'Force Discharge': 'Mode 8 - PV and BAT control - Duration',
           'Freeze Charge': 'Enabled No Discharge',
           'Freeze Discharge': 'Export-First Battery Limit'} %}
        {{ map.get( operation, 'Disabled' ) }}
      activeP: >-
        {% set dischargePower = (power | int(defaultPower)) if power is defined
        else defaultPower %} {% set chargePower = (0 - dischargePower) %} {% set map
        = {
           'Disabled': 0,
           'Force Charge': chargePower,
           'Force Discharge': dischargePower,
           'Freeze Charge': 0,
           'Freeze Discharge': 0} %}
        {{ map.get( operation, 0 ) }}
  - action: number.set_value
    data:
      value: "{{ activeP }}"
    target:
      entity_id: number.solax_remotecontrol_push_mode_power_8_9
  - action: number.set_value
    data:
      value: "{{ maxPvPower }}"
    target:
      entity_id: number.solax_remotecontrol_pv_power_limit
  - action: number.set_value
    data:
      value: "30"
    target:
      entity_id: number.solax_remotecontrol_duration
  - action: number.set_value
    data:
      value: "300"
    target:
      entity_id: number.solax_remotecontrol_timeout
  - action: number.set_value
    data:
      value: "{{ duration if duration is defined else 28800 }}"
    target:
      entity_id: number.solax_remotecontrol_autorepeat_duration
  - action: select.select_option
    data:
      option: VPP Off
    target:
      entity_id: select.solax_inverter_remotecontrol_timeout_next_motion_mode_1_9
  - action: select.select_option
    data:
      option: "{{ mode if mode is defined else Disabled }}"
    target:
      entity_id: select.solax_remotecontrol_power_control_mode
  - action: button.press
    data: {}
    enabled: true
    target:
      entity_id: button.solax_powercontrolmode8_trigger
mode: queued
max: 10
```

- To use Mode 8 power control, ensure the following entities are enabled:

    - number.solax_remotecontrol_push_mode_power_8_9
    - number.solax_remotecontrol_pv_power_limit
    - number.solax_remotecontrol_duration
    - number.solax_remotecontrol_timeout
    - number.solax_remotecontrol_autorepeat_duration
    - select.solax_remotecontrol_timeout_next_motion_mode_1_9
    - select.solax_remotecontrol_power_control_mode
    - button.solax_powercontrolmode8_trigger
    - sensor.solax_house_load_alt

- If you have a second energy meter, also ensure the following entity is enabled:

    - sensor.solax_meter_2_measured_power

      Starting with version 2026.10.01 of the Solax Modbus integration, House Load Alt (`sensor.solax_house_load_alt`) is a required input to the Mode 8 trigger: unless it's enabled, Predbat's commands sent to the inverter will be ignored. The Home Assistant log then shows `SolaX: stopping powercontrolmode8_trigger because a required control input is invalid: ['house_load_alt']` (see [issue #6059](https://github.com/springfall2008/batpred/issues/6059)). If you have a second power meter, the 'Meter 2 Measured Power' sensor (`sensor.solax_meter_2_measured_power`) is also required, as this is one of the inputs House Load Alt is calculated from if you have multiple power meters.

      As with the other entities, the prefix may differ on your system (e.g. `sensor.solax_inverter_house_load_alt`). Please note some of these entities may have very different names if the integration was first added on newer versions of Home Assistant due to changes in the way HA generates entity IDs.

- From version 2026.12.1 of the Solax Modbus integration, all of the remote control entities used by the Mode 1 and Mode 8 scripts are in a child device called 'Remote Control Auto', which makes the entity IDs easier to find.
Make sure all the entities in this child device are enabled. The entity IDs are unchanged, so an existing setup doesn't need changing.
If you can't see the child device on 2026.12.1 or newer it may have been disabled: check that the 'Remote Control Functionality (VPP)' option is enabled in the Solax integration's device configuration.

- Predbat needs a 'Todays House Load' sensor.
The Solax integration version 2026.01.2 and newer can provide this for you by enabling the "Enable Dashboard Virtual Device" option in the Home Assistant device configuration. This will provide a sensor called "Home Consumption Energy" (`sensor.solax_energy_dashboard_solax_home_consumption_power`) which can be used for this purpose.

  Or you can create your own:

    - Create a helper entity of type 'Integral', set the Name to 'Todays House Load Integral', Metric Prefix to 'k (kilo)', Time unit to 'Hours', Input sensor to 'House Load', Integration method to 'Trapezoidal', Precision to '2'
    and Max sub-interval to '0:05:00'
    - Create a helper entity of type 'Utility Meter', set the Name to 'Todays House Load', Input sensor to 'Todays House Load Integral' (that you just created) and Meter Reset Cycle to 'Daily'

- If you are using the inverter in Backup mode then you will need to set **input_number.predbat_set_reserve_min** to no lower than 15% minimum SoC, other modes allow a lower minimum SoC of 10%. This is a Solax limitation.

- It has been reported by one Solax user that his inverter did not respond to commands from either the mode 1 or mode 8 scripts.
The fix was to enable the hidden HA entity 'VPP Exit Idle Enable' and then change the entity value from Disabled to Enabled. Once this was Enabled the inverter responded correctly to Predbat commands.

- When you first start Predbat, check the [Predbat log](output-data.md#predbat-logfile) to confirm that the correct sensor names are identified by the regular expressions in `apps.yaml`. Any non-matching expressions should be investigated and resolved.
- You may well get a warning message in the logs that Predbat [cannot learn the battery rate grids](faq.md#warn-cannot-find-battery-charge-rate-grid). Either configure [battery charge and discharge rates](apps-yaml.md#battery-chargedischarge-curves) in `apps.yaml` using appropriate inverter sensors (if available) or create a dummy default curve based on manufacturers information.

Please see this ticket in Github for ongoing discussion: <https://github.com/springfall2008/batpred/issues/259>

## Solax Gen2 Inverters

SolaX Gen2 hybrid inverters (e.g. the SK-SU5000e) are read and controlled through the same [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) as the Gen4+ inverters, but they cannot use the Gen4+ template.
Gen2 has no remote control (Mode 8) and no Manual Mode / Force Charge select. It is a timed charge inverter instead, similar to GivEnergy:

| | Gen2 (e.g. SK-SU5000e) | Gen4+ |
| :--- | :--- | :--- |
| Control | Charger Use Mode "Force Time Use" plus charge/discharge slot 1 times | Remote control (Mode 1 or Mode 8) |
| Charge/discharge rate | Battery current in Amps (0-50 A) | Power in Watts |
| Charger Use Mode options | Self Use Mode, Force Time Use, Back Up Mode | adds Manual Mode, Peak Shaving, Smart Schedule |
| Reserve | Battery Minimum Capacity (10-99%) | Self Use discharge min SoC |

The inverter's charge and discharge slot 1 are set once to cover the whole day (00:00-23:59), and Predbat starts and stops charging and discharging by switching the inverter's Charger Use Mode instead of rewriting the slot times.
Predbat turns two `input_boolean` helpers per inverter on and off, and a Home Assistant automation follows them, switching Charger Use Mode to "Force Time Use" while either is on and back to "Self Use Mode" when both are off.
Predbat also writes the battery charge and discharge current, and the reserve. This avoids a slow Modbus write and read-back of four time registers on every change.
Thanks @MJP-76 for this configuration.

- Copy the template [solax_gen2.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_gen2.yaml) over your `apps.yaml`
- Install and configure the Solax Modbus integration and confirm that it is connected to your inverter. The template assumes the integration's default `solax` entity prefix; if yours is different (e.g. `solax_inverter_`), change the entity names in `apps.yaml` and in the automation below
- On the inverter, set charge slot 1 (`time.solax_charge_start_1` / `time.solax_charge_end_1`) and discharge slot 1 (`time.solax_discharge_start_1` / `time.solax_discharge_end_1`) to 00:00-23:59. Predbat doesn't write these, so you only do this once
- Turn **switch.predbat_inverter_set_charge_before** off. With the slots always open, Predbat must only turn the helpers on when a charge or export actually starts, not up to a plan interval before it as it normally does
- Create two helpers (Settings / Devices & services / Helpers / Create helper / Toggle) per inverter: `input_boolean.predbat_solax_charge_enable` and `input_boolean.predbat_solax_discharge_enable`.
  Keep them as two separate helpers: Predbat turns the discharge helper off while it is charging, and vice-versa
- Create the following automation, which keeps the inverter's Charger Use Mode in step with the helpers:

```yaml
alias: Predbat SolaX Gen2 Charger Use Mode
description: Force Time Use while Predbat has a charge or discharge enabled, Self Use otherwise
mode: queued
triggers:
  - trigger: state
    entity_id:
      - input_boolean.predbat_solax_charge_enable
      - input_boolean.predbat_solax_discharge_enable
  - trigger: homeassistant
    event: start
variables:
  wanted: >-
    {{ 'Force Time Use'
       if is_state('input_boolean.predbat_solax_charge_enable', 'on')
       or is_state('input_boolean.predbat_solax_discharge_enable', 'on')
       else 'Self Use Mode' }}
conditions:
  - condition: template
    value_template: "{{ states('select.solax_charger_use_mode') != wanted }}"
actions:
  - action: select.select_option
    target:
      entity_id: select.solax_charger_use_mode
    data:
      option: "{{ wanted }}"
```

- In `apps.yaml`:
    - Set **soc_max** to your battery size in kWh
    - Set **battery_voltage** to the nominal *maximum* voltage of your battery (e.g. 52 for a Pylontech US3000 stack). Predbat uses it to convert the charge and discharge power it wants into Amps
    - Keep **battery_rate_max** at about 2200-2400 W per inverter on a 48 V battery. Gen2's battery current register is limited to 50 A, and 2600 W on a 48 V battery would need 54 A. The template uses 2200 W to leave some margin
    - Set **inverter_limit** to the AC rating of your inverter (5000 for the SK-SU5000e)
    - Check the sign of **grid_power**: the template assumes `sensor.solax_measured_power` is positive while exporting. If it reads positive while importing, set **grid_power_invert** to true
    - Gen2 has no house load energy sensor, so create a **load_today** sensor as described in [Data from Home Assistant](apps-yaml.md#data-from-home-assistant). Include battery charge and discharge in it, not just solar, import and export
- Delete the `template: True` line and restart Predbat

**Two Gen2 inverters:**

- Set `num_inverters: 2`, and uncomment the second entry in each list in the template, changing the entity names to those of your second inverter. Create a second pair of helpers and a second copy of the automation for the second inverter
- Set **soc_max** for each inverter separately: the batteries don't have to be the same size
- **load_power** and **grid_power** need one entry per inverter, but if you use one whole-house sensor for them (e.g. a separate energy meter such as an IAMMETER), set the second inverter's entry to `0`. Pointing both entries at the same sensor makes Predbat count the house load twice. **pv_power** and **pv_today** stay per inverter
- Users have found charge balancing works poorly on Gen2, as it drops the charge rate of the fuller inverter to 0 during a charge. Turn **switch.predbat_balance_inverters_charge** and **switch.predbat_balance_inverters_crosscharge** off and leave **switch.predbat_balance_inverters_discharge** on

Notes:

- **Forced export needs the inverter's grid export setting enabled.** In "Force Time Use" the discharge slot only discharges the battery to cover the house load unless grid export is also enabled on the inverter. If it isn't, Predbat in "Control charge & discharge" mode will only ever discharge to the house, never export
- If you have your own helper or automation that writes to Battery Minimum Capacity (`number.solax_battery_minimum_capacity`), remove it or it will overwrite the reserve Predbat sets whenever the helper changes
- Predbat turns a helper off at the first cycle after a charge or export ends, so it can run on for up to one plan interval (5 minutes by default) past the end of the slot
- The Gen2 battery current registers have a scale of 0.01 (Gen3 and later use 0.1). If the current Predbat writes reads back ten times too big or too small, check that the Solax Modbus integration has detected your inverter as Gen2

## Solis Cloud

**Experimental**

- Predbat now has a built-in Solis cloud integration.

See the components documentation for details [Components - Solis cloud](components.md#solis-cloud-api-solis)

## Solis Inverters before FB00

To run PredBat with Solis hybrid inverters with firmware level prior to FB00 (you can recognise these by having fewer than 6 slots for charging times), follow the following steps:

1. Install PredBat as per the [Installation Summary](installation-summary.md)

2. Ensure that you have the Solax Modbus integration running and select the inverter type solis.
   There are a number of entities which this integration disables by default that you will need to enable via the Home Assistant GUI:

   | Name                         | Description     |
   |:---------------------------- |:--------------- |
   | `sensor.solis_rtc`           | Real Time Clock |
   | `sensor.solis_battery_power` | Battery Power   |

3. Copy the template <https://github.com/springfall2008/batpred/blob/main/templates/ginlong_solis.yaml> over the top of your `apps.yaml`, and modify it for your system

4. Set **solax_modbus_new** in `apps.yaml` to True if you have integration version 2024.03.2 or greater

5. Ensure that the inverter is set to Control Mode 35 - on the Solax integration this is `Timed Charge/Discharge`.
   If you want to use the `Reserve` functionality within PredBat you will need to select `Backup/Reserve` (code 51) instead but be aware that this is not fully tested.
   In due course, these mode settings will be incorporated into the code.
   With **energy_control_switch** set in `apps.yaml` Predbat switches the Timed Charge/Discharge mode on and off itself. Without it, Predbat warns, at most once an hour for each warning (as Info in between), when it cannot make sure of grid charging, or cannot set timed discharge for a forced export or an export hold.

6. Your inverter will require a "button press" triggered by Predbat to update the schedules. Some Solis inverter integrations feature a combined charge/discharge update button, in which case a single `apps.yaml` entry of:

```yaml
  charge_discharge_update_button:
    - button.solis_update_charge_discharge_times
```

7. Ensure the correct entity IDs are used for your specific inverter setup. These entries should correspond to the buttons exposed by your Home Assistant Solis integration.

## Solis Inverters FB00 or later

To run PredBat with Solis hybrid inverters with firmware level FB00 or later (you can recognise these by having 6 slots for charging times), follow the following steps:

1. Install PredBat as per the [Installation Summary](installation-summary.md)

2. Install wills106's [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) and select the inverter type **Solis FB00** (not **Solis**).
   This is the integration the `GS_fb00` inverter type and its template are written and tested for: Predbat's freeze, hold and export control relies on the entities it creates, in particular the Energy Storage Control Switch (see step 5).
   There are a number of entities which this integration disables by default that you will need to enable via the Home Assistant GUI:

   | Name                         | Description     |
   |:---------------------------- |:--------------- |
   | `sensor.solis_rtc`           | Real Time Clock |
   | `sensor.solis_battery_power` | Battery Power   |

3. Copy the template <https://github.com/springfall2008/batpred/blob/main/templates/ginlong_solis_fb00.yaml> over the top of your `apps.yaml`, and modify it for your system:

- Set **battery_rate_max**, **soc_max** and **inverter_limit** to match your inverter and battery

- Check that each entity name matches the ones your Solax Modbus integration created, as the prefixes depend on the name you gave the integration

- **grid_power** uses the Solis meter (`sensor.solis_meter_active_power`), which already reports import as negative so no invert is needed. If your Solis meter is not at the grid connection, point it at another grid sensor instead (see the comments in the template)

- Lastly you will need to comment out or delete the **template** line to enable the configuration

4. Save the file as `apps.yaml` to the appropriate [Predbat software directory](apps-yaml.md#appsyaml-settings).

5. Predbat keeps the inverter's Energy Storage Control Switch (**energy_control_switch** in `apps.yaml`) on `Backup/Reserve`: Self-Use with the inverter's Battery Reserve switched on and grid charging allowed.
   This firmware has no separate `Timed Charge/Discharge` control mode - timed charging and exporting are turned on and off for each slot instead, and Predbat does this using the slot 1 enable switches (**scheduled_charge_enable** and **scheduled_discharge_enable** in `apps.yaml`).
   The Battery Reserve makes the Reserved SOC (**reserve** in `apps.yaml`, `number.solis_inverter_backup_mode_soc`) a real discharge floor, so Predbat can hold the battery on it - for **freeze charging**, while a car or iBoost charges, and when it holds a charge at its target. Turn on **switch.predbat_set_reserve_enable** for these holds.
   Grid charging matters too: in any of the `No Grid Charging` modes a charge slot cannot charge from the grid, so Predbat puts the switch back to `Backup/Reserve` if it finds it there (for example after a period controlled by SolisCloud).
   During a freeze or hold Predbat switches to `Backup/Reserve - No Grid Charging`, so the inverter does not import from the grid to reach the raised reserve, and back to `Backup/Reserve` afterwards.
   For **freeze exporting** it switches to `Feed-in priority - No Grid Charging`, so solar goes to the house and then the grid rather than into the battery, while the battery still covers the house load down to the inverter's own minimum SoC.
   If **energy_control_switch** is missing from your `apps.yaml`, Predbat cannot change the switch, and no single setting covers both charge slots and holds: charge slots need `Backup/Reserve`, while freeze charging and holds need `Backup/Reserve - No Grid Charging`. On `Backup/Reserve`, which allows grid charging, the inverter imports from the grid to reach a reserve Predbat raises for a hold; on a `No Grid Charging` mode a charge slot cannot charge from the grid; and on a mode without the Battery Reserve the battery keeps discharging. Either move the switch by hand between the two settings, or add **energy_control_switch** so Predbat does it. Predbat warns about this during charge slots and during freeze charging and holds, each warning at most once an hour (as Info in between).
   If you use the pre-FB00 setup (`inverter_type: "GS"`) on this firmware, charging can appear to work but exports will not, and Predbat will repeatedly report control interference on the Energy Storage Control Switch.

6. Note: Predbat will read the minimum SoC level set on the inverter via **number.solis_inverter_battery_minimum_soc** configured in `apps.yaml`.
   You must set the minimum SoC level that Predbat will set in **input_number.predbat_set_reserve_min** to at least 1% more than the inverter minimum SoC.<BR>
   So for example, if the inverter minimum SoC is set to 20%, predbat_set_reserve_min must be set to at least 21%. If this is not done then when Predbat sets the reserve SoC, the instruction will be rejected by the inverter and Predbat will error.

7. Ensure the correct entity IDs are used for your specific inverter setup. These entries should correspond to the buttons exposed by your Home Assistant Solis integration.

## Solis local

Uses a custom inverter definition to integrate locally via [Pho3niX90's modbus integration](https://github.com/Pho3niX90/solis_modbus).

### Solis high-voltage battery inverters (e.g. RHI-3P)

Solis three-phase hybrids such as the RHI-3P-10K-HVES-5G use a high-voltage battery (several hundred volts) rather than a 48V one.
Users have run these with `inverter_type: GS_fb00` and Pho3niX90's [solis_modbus integration](https://github.com/Pho3niX90/solis_modbus). Thanks @Gammaed for testing this.

- **battery_voltage**: set it to your battery's nominal voltage, for example `480`. Predbat sets the charge and discharge current by dividing its planned power by **battery_voltage**,
so the FB00 template's value of 52 gives a current roughly ten times too high, which the inverter rejects (its time-of-use slot currents only go up to 25A)
- **Discharge rate**: point **timed_discharge_current** at the time-of-use slot 1 discharge current, for example `number.solis_rhi_3p_grid_time_of_use_discharge_battery_current_slot_1` (check the name your integration created). The inverter follows it
- **Charge rate**: the RHI-3P ignores the time-of-use slot charge current, so pointing **timed_charge_current** at it has no effect. Only the inverter's battery max charge current limits charging,
and Predbat can't write that directly because it sets **charge_rate** in watts while that entity is in amps. Either:
    - let the battery charge at its full rate, setting the battery max charge current yourself (or with a load balancer protecting your main fuse), or
    - point **charge_rate** at an `input_number` helper in watts and use an automation to divide it by your battery voltage and write the result to the battery max charge current.
    Don't do this if a load balancer also writes that entity, as the two will overwrite each other
- If you set **inverter_limit_charge** or **inverter_limit_discharge**, give them as numbers in watts (for example `10000`)

## Sungrow SH Inverters

Sungrow SH hybrid inverters (SH5.0RT, SH10RT, SH6.0RS, etc.) are read and controlled locally over Modbus by mkaiser's [Sungrow SHx Modbus package](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant). Predbat has no built-in Sungrow inverter type, so it uses a custom inverter definition and controls the inverter through Home Assistant services.

When Predbat charges or exports, it sets the forced charge/discharge power, puts the inverter's **EMS mode** into "Forced mode", and sets **Battery forced charge discharge** to "Forced charge" or "Forced discharge". When it stops, it sets the command back to "Stop (default)" and the EMS mode back to "Self-consumption mode (default)".
The order matters: the EMS mode has to be in "Forced mode" before the forced command is sent, and the command has to be stopped before leaving forced mode.
Thanks @shelldor, @A-ssson and @fllash333 for this configuration.

- Install mkaiser's Modbus package as described in its README and confirm that its sensors are working, and that you can change the **EMS mode**, **Battery forced charge discharge**, **Battery forced charge discharge power** and **Battery max charge/discharge power** controls from Home Assistant
- Copy the template [sungrow_sh.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sungrow_sh.yaml) over your `apps.yaml`
- Set **soc_max** to the *usable* size of your battery in kWh. The package's `sensor.battery_level` runs from 0 to 100% across the range between the inverter's minimum and maximum SoC settings, so usable size = capacity × (max SoC - min SoC) / 100
- Set **battery_rate_max** to your battery's maximum charge/discharge power (the `sungrow_modbus_battery_max_power` value in your `secrets.yaml`) and **inverter_limit** to the AC rating of your inverter (e.g. 10000 for an SH10RT)
- Delete the `template: True` line and restart Predbat

Notes:

- The charge and discharge slot times are not used. You don't need `charge_start_time`, `charge_end_time`, `discharge_start_time` or `discharge_end_time` entries or helpers, as the inverter definition sets **has_charge_enable_time** and **has_discharge_enable_time** to False and Predbat creates its own placeholders
- You don't need an `inverter_mode` entry or helper either. Sungrow has no GivEnergy-style mode select, so Predbat keeps its own placeholder for it
- `idle_start_service` is not a Predbat setting and is ignored if you add it
- Older versions of mkaiser's package used `input_select.set_sg_ems_mode`, `input_select.set_sg_battery_forced_charge_discharge_cmd` and `input_number.set_sg_*` helpers rather than the `select.` and `number.` entities, and their **Daily consumed energy** left out grid import, which skews Predbat's overnight load prediction.
  Update to the current version, or if you can't, use the helper names in the services and create a house load sensor as described in [Data from Home Assistant](apps-yaml.md#data-from-home-assistant)
- **Thermal management:** Sungrow inverters can get hot at full charge or export power. Rather than lowering **battery_rate_max**, you can leave it at the inverter maximum and use a Home Assistant automation that watches `sensor.inverter_temperature` and lowers `number.battery_forced_charge_discharge_power` when the inverter is hot. Predbat reads the lower limit back and replans around it
- **Master/slave pairs** (e.g. two SH10RT with solar on the master only): users have run these as one Predbat inverter, with `soc_max`, `battery_rate_max` and `inverter_limit` set to the totals for both, and each service calling the EMS mode and forced command controls of both inverters (master first)
- Freeze charge and freeze export are turned off in the inverter definition. Some users approximate them with `charge_freeze_service` and `discharge_freeze_service` services that set the battery max discharge (or charge) power to its minimum, but as Predbat also writes those controls as its **charge_rate** and **discharge_rate**, test this carefully on your own system first

## Sunsynk Cloud

**Experimental**

Predbat has a built-in Sunsynk Cloud integration for Sunsynk (DEYE-family) hybrid inverters via the Sunsynk Connect cloud API, providing monitoring and, once confirmed on your own hardware, battery control - no local Modbus/RS485 Home Assistant integration is required. This is a different integration from the [local Modbus SunSynk integration](#sunsynk) described below - use Sunsynk Cloud if you don't have, or don't want to run, local dongle/Modbus access.

Nobody on the Predbat project has a Sunsynk account, so this integration's wire format is inferred from two third-party open-source clients rather than documented. A standalone diagnostics CLI is included specifically so you can verify it against your own inverter before trusting Predbat with control.

### Sunsynk Connect account and region

You need a Sunsynk Connect account e-mail and password - the same login used by the Sunsynk phone app. Add them to `apps.yaml`:

```yaml
  sunsynk_username: !secret sunsynk_username
  sunsynk_password: !secret sunsynk_password
  sunsynk_region: 'sunsynk'
  sunsynk_automatic: true
  sunsynk_control_enable: true
```

Keep your Sunsynk login in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Set `sunsynk_region` to `'inteless'` instead of `'sunsynk'` if your account logs in via the `pv.inteless.com` host rather than `api.sunsynk.net` - check with your installer, or try the [diagnostics CLI](#verifying-with-the-sunsynk-diagnostics-cli) below with each region if you are not sure.

### Sunsynk Cloud on Predbat.com (SaaS)

None of the above credentials are needed - connect your Sunsynk Connect account through Predbat.com and the token is injected and refreshed by the platform (`sunsynk_auth_method: 'oauth'`).

### Verifying with the Sunsynk diagnostics CLI

Before turning on control, run the standalone CLI from the `apps/predbat` directory to confirm the account logs in and that the readings match the Sunsynk app:

```bash
cd apps/predbat
python3 sunsynk.py --username you@example.com --password your-password
```

If login fails, retry with the pre-2025 plaintext login:

```bash
python3 sunsynk.py --username you@example.com --password your-password --auth-method password_legacy
```

Useful flags:

- `--region sunsynk|inteless` - select the API region (default `sunsynk`)
- `--serial <sn>` - restrict to one inverter instead of every inverter on the account
- `--dump-settings` - print the full settings object, useful for confirming the current work mode and slot layout against the app
- `--automatic` - run `automatic_config()` on the first cycle and print every Predbat setting it binds, to check the bindings against your own account (writes nothing to the inverter)
- `--write-test` - build a harmless self-use-at-floor schedule, show it, and offer to send it after confirmation - use this to verify a write actually reaches the inverter, and how long the dongle takes to apply it

Check the dumped `soc`, `battery_power`, `grid_power`, `load_power` and `pv_power` readings against the Sunsynk app, and in particular note whether `battery_power` is positive while charging or while discharging - this sign convention has not been confirmed on real hardware and getting it wrong would invert Predbat's whole model of the battery. Please report your findings via a GitHub issue so the assumption can be confirmed or corrected.

### Sunsynk Cloud automatic configuration

Set `sunsynk_automatic: true` to have Predbat discover every inverter on your Sunsynk Connect account and wire up all the sensor and schedule control entities automatically - no manual `apps.yaml` sensor configuration is required.

On a site with a grid CT (or limiter) fitted, the published `export_today` is worked out by Predbat from the CT reading (`limiterTotalPower`) at each poll, not taken from the inverter's own export counter (`etodayTo`): the inverter counts at its grid port, so it also counts any house load wired on the grid side of the inverter as export. A site with no CT keeps the inverter's counter. Bear in mind:

- `import_today` still comes from the inverter's import counter (`etodayFrom`).
- The total is an estimate built from readings taken at the poll interval, so an export shorter than one poll can be missed.
- It starts from zero, so on the day you upgrade the published export total drops part-way through the day: only exports after the upgrade are counted that day.
- If the CT reading stops arriving, the total stops increasing and a warning is logged; it does not fall back to the inverter's counter.

### Sunsynk Cloud inverter control

`sunsynk_control_enable` defaults to `true`, so Predbat drives the inverter as soon as the component is configured. Set it to `false` for monitoring only.

Because the write format is inferred from third-party clients rather than documented by Sunsynk, it is worth running the diagnostics CLI against your own inverter before relying on control, and switching it off if anything looks wrong. Two behaviours to be aware of either way:

- There is a single whole-object settings endpoint. Predbat reads the settings immediately before every write and writes the whole object back, so using the Sunsynk phone app at the same time can overwrite Predbat's change, and vice versa - the last writer wins
- A write reaching the cloud does not mean the inverter has applied it. The dongle picks up new settings on its next poll, typically one to five minutes later

See the components documentation for details: [Components - Sunsynk Cloud API](components.md#sunsynk-cloud-api-sunsynk)

## Sunsynk

- Copy the Sunsynk template over the top of your `apps.yaml`, and edit for your system.
- Create the following Home Assistant automations:

```yaml
alias: Predbat Charge / Discharge Control
description: "Turn SunSynk charge/discharge on/off to mirror Predbat"
trigger:
  - platform: state
    entity_id:
      - binary_sensor.predbat_charging
    to: "on"
    id: predbat_charge_on
  - platform: state
    entity_id:
      - binary_sensor.predbat_charging
    to: "off"
    id: predbat_charge_off
  - platform: state
    entity_id:
      - binary_sensor.predbat_exporting
    to: "on"
    id: predbat_discharge_on
  - platform: state
    entity_id:
      - binary_sensor.predbat_exporting
    to: "off"
    id: predbat_discharge_off
condition: []
action:
    - choose:
      - conditions:
          - condition: trigger
            id:
              - predbat_charge_on
        sequence:
          - service: switch.turn_on
            data: {}
            target:
              entity_id: switch.sunsynk_grid_charge_timezone1
      - conditions:
          - condition: trigger
            id:
              - predbat_charge_off
        sequence:
          - service: switch.turn_off
            target:
              entity_id:
                - switch.sunsynk_grid_charge_timezone1
            data: {}
      - conditions:
          - condition: trigger
            id:
              - predbat_discharge_on
        sequence:
          - service: switch.turn_on
            data: {}
            target:
              entity_id: switch.sunsynk_solar_sell
      - conditions:
          - condition: trigger
            id:
              - predbat_discharge_off
        sequence:
          - service: switch.turn_off
            target:
              entity_id:
                - switch.sunsynk_solar_sell
            data: {}
mode: single
```

- This automation switches grid charge from `binary_sensor.predbat_charging`, which stays on for the whole charge slot, including `Hold charging` and `Freeze charging` (see the [Kostal Plenticore](#kostal-plenticore) section).
  Grid charge therefore stays enabled through a planned hold.
  That is expected to be harmless here, because the template binds `charge_limit` to `number.sunsynk_set_soc_timezone1`, so the inverter stops grid charging at the target SoC Predbat wrote for the slot.
  This has not been confirmed on Sunsynk hardware.
  If your battery keeps charging past the planned level during a hold, switch grid charge from whether the `run_state` attribute of `predbat.status` starts with `Charging` instead (Predbat v9.4.3 or later), as the Kostal automation does.
- Optional: create the following automation to prevent export when the current export price is negative.
    - On negative price, it sets Sunsynk to `Zero export to CT` and turns off `switch.sunsynk_solar_sell`
    - On positive price, it only turns `switch.sunsynk_solar_sell` back on (it does not restore work mode)
    - `grid_export_now` is an attribute of `sensor.predbat_marginal_energy_costs`

```yaml
alias: "Sunsynk - Negative Export Price Safety"
description: "Set Zero export to CT on negative export price and re-enable solar_sell when price recovers"
trigger:
  - platform: template
    value_template: >
      {{ (state_attr('sensor.predbat_marginal_energy_costs', 'grid_export_now') | float(9999)) < 0 }}
    for: "00:02:00"
    id: negative_price

  - platform: template
    value_template: >
      {{ (state_attr('sensor.predbat_marginal_energy_costs', 'grid_export_now') | float(-9999)) > 1 }}
    for: "00:02:00"
    id: positive_price

condition: []
action:
  - choose:
      - conditions:
          - condition: trigger
            id: negative_price
        sequence:
          - service: select.select_option
            target:
              entity_id: select.sunsynk_work_mode
            data:
              option: "Zero export to CT"
          - service: switch.turn_off
            target:
              entity_id: switch.sunsynk_solar_sell

      - conditions:
          - condition: trigger
            id: positive_price
        sequence:
          - service: switch.turn_on
            target:
              entity_id: switch.sunsynk_solar_sell
mode: single
```

```yaml
alias: PredBat - Copy Charge Limit
description: Copy Battery SoC to all timezone (time) slots
trigger:
  - platform: state
    entity_id:
      - number.sunsynk_set_soc_timezone1
    to: null
condition: []
action:
  - service: number.set_value
    data_template:
      entity_id:
        - number.sunsynk_set_soc_timezone2
        - number.sunsynk_set_soc_timezone3
        - number.sunsynk_set_soc_timezone4
        - number.sunsynk_set_soc_timezone5
        - number.sunsynk_set_soc_timezone6
      value: "{{ states('number.sunsynk_set_soc_timezone1')|int(20) }}"
mode: single
```

- Create the following templates sensors in your `configuration.yaml`:

```yaml
template:
  sensor:
    - name: "sunsynk_max_battery_charge_rate"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.sunsynk_battery_max_charge_current_limit')|int,states('sensor.sunsynk_battery_charge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_max_battery_discharge_rate"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.sunsynk_battery_max_discharge_current_limit')|int,states('sensor.sunsynk_battery_discharge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_charge_rate_calc"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.test_sunsynk_battery_max_charge_current')|int,states('sensor.sunsynk_battery_charge_limit_current')|int]|min
        * states('sensor.sunsynk_battery_voltage')|float]|min }}

    - name: "sunsynk_discharge_rate_calc"
      unit_of_measurement: "w"
      state_class: measurement
      state: >
        {{ [8000,[states('input_number.test_sunsynk_battery_max_discharge_current')|int,states('sensor.sunsynk_battery_discharge_limit_current')|int]|min
         * states('sensor.sunsynk_battery_voltage')|float]|min }}
```

## Tesla Powerwall

### Teslemetry component (beta)

!!! warning "Beta"
    Predbat's built-in Teslemetry component is in **beta** and under active development. It is not yet recommended for general use - expect issues and please report them on GitHub. For a proven setup today, use the [manual configuration](#manual-configuration-via-home-assistant-integrations) below.

The component needs only your token in `apps.yaml` and no Home Assistant Tesla integration (`site_id` is optional - omit it to use the first site on your account):

```yaml
  teslemetry_key: !secret teslemetry_key
  teslemetry_site_id: 'your-energy-site-id'  # optional: omit to use the first site on your account
  teslemetry_automatic: True
  #teslemetry_tbc_control: False  # optional: on by default, uncomment to opt out - see below
```

Keep the token in `secrets.yaml` rather than in `apps.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets).

Copy the template [teslemetry.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry.yaml) over the top of your `apps.yaml` and edit for your system. See [Tesla Powerwall Teslemetry API](components.md#tesla-powerwall-teslemetry-api-teslemetry) for details.

`teslemetry_tbc_control` is on by default - that is the default *within* this beta component, which as a whole is still covered by the beta warning above; it is not a statement that the control path has graduated. Predbat pushes a control-signal tariff (0p over the charge window, 100p over the export window once it has started, 50p import elsewhere) and switches the Powerwall to Time-Based Control, so Tesla's own Opticaster runs the charge at full rate rather than the slower reserve-driven charge. When neither window is in the tariff it is a flat 50p, which gives Time-Based Control no reason to cover house load from the battery, so in that state Predbat uses Self-Powered mode instead and switches back to Time-Based Control as soon as a window is committed. Expect the Tesla app to move between the two modes during the day. While it is on, Predbat's charge and export target percentages are advisory, because Tesla decides how much energy actually moves. Grid charging under this mode is on inside a charge window that is below target, and off everywhere else (including the demand and export states) apart from the short top-up described next. Powerwall firmware since 25.18.4 honours a backup reserve of 0-80% or exactly 100%, nothing in between, and it fills a 100% reserve from the grid whatever the grid-charging setting says. So when Predbat wants to hold the battery somewhere from 81% to 96% - a freeze charge, a hold at a charge target, or a `set_reserve_min` set that high - it sets the reserve to 80% with grid charging off, so the battery covers the house, and once the battery falls more than 3% below the hold level it tops it back up with a 100% reserve, stopping at the hold level. A hold at 97% or above uses 100%, as the top-up is then at most a few percent. The hold is saved, so a restart within 30 minutes carries on from the same hold level. A change of control state (to charging, exporting or idle) ends the hold. The exception is a hold for the car: so the battery never feeds the car, above 80% it uses a 100% reserve, which tops the battery up from the grid while the car charges. Predbat logs this once, the first time it happens, and the same hold rule applies with `teslemetry_tbc_control` off. To opt out, set `teslemetry_tbc_control: False`: Predbat then pushes your real import/export rates and drives the charge through the backup reserve instead - slower, but the charge and export targets are enforced.

### Teslemetry local control

This setup drives the Powerwall through the [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) Home Assistant integration with the energy site paired to its local Powerwall gateway. Predbat reads everything from Home Assistant entities and controls the battery only with the integration's `teslemetry.dispatch_battery_power` and `teslemetry.resume_battery_operation` actions, so no Teslemetry token goes in `apps.yaml` and the commands go over your local network.

- Install the [Teslemetry integration](https://github.com/Teslemetry/hass-teslemetry) v2026.10.24 or later from the [Marketplace](install.md#hacs-and-the-marketplace) (or HACS on Home Assistant 2026.10 or older), which provides `teslemetry.dispatch_battery_power` and `teslemetry.resume_battery_operation`, and pair your energy site with its local Powerwall gateway
- Copy the template [teslemetry_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry_local.yaml) over the top of your `apps.yaml`, and edit for your system
- Create the two Number helpers and the two pack-total template sensors that the template describes, and set `device_id` to your energy site's device id

Charging dispatches the battery at minus the charge rate Predbat chose, exporting dispatches it at the discharge rate, and charge or export freeze dispatches 0 W to hold it. Predbat writes a new rate after it sends the dispatch, so the first dispatch of a charge or export window can run at the previous rate (after idle, the maximum) for one cycle. Each dispatch lasts 10 minutes and is re-sent every Predbat cycle, so the Powerwall returns to its normal operation on its own if Predbat stops. Predbat never changes the operation mode, export rule, grid charging or backup reserve with this template.

### How Predbat reads a Powerwall's battery level

Tesla's cloud only updates the battery percentage about every 5 minutes, although the battery power updates every time Predbat polls (every 2 minutes). During a fast export that can leave the reading several percent behind the real battery, so an export would run past its target before Predbat saw it arrive.

So Predbat estimates the level in between. When the percentage changes, Predbat takes it as up to date, then works the level down from it using the battery power it measures, every minute, allowing for your battery discharge and inverter losses (`battery_loss_discharge`, `inverter_loss`). The estimate only ever moves down from the last reading: while charging, Predbat uses the reading as it is, so a hold can never ask the Powerwall for a reserve above its real level (which it would fill from the grid). The `sensor.predbat_teslemetry_soc` sensor shows the estimate, with the reading Tesla last reported in its `raw_percent` attribute and that reading's age in `raw_age_seconds`.

### How Predbat holds a Powerwall

This applies to both the Teslemetry component and the manual configuration below (`inverter_type: TESLA`).

A Powerwall has no way to pause its discharge, so when the plan holds the battery (Freeze charging, Hold charging, Hold for car, Hold for iBoost) Predbat sets the backup reserve to the battery's current charge level, **rounded down** to a whole percent. On most other inverters the reserve is set 1% above the charge level, but a Powerwall charges from the grid to reach a backup reserve above its charge level - even with grid charging turned off - so that would turn every hold into a grid import at whatever the current rate is.

The trade-off is that the battery may drift down by just under 1% before the reserve stops it. If the reserve minimum (`set_reserve_min` / `battery_min_soc`) is above the current charge level, the reserve is still set to that minimum and the Powerwall will charge up to it.

A Powerwall can't hold flat anywhere from 81% to 96%. It honours a reserve of 0-80% or exactly 100%, so a hold in that band runs as a cycle: the battery covers the house, then the grid tops it back up (see the Teslemetry component above). Each top-up loses energy on the way into and out of the battery. When it plans, Predbat counts that loss against a hold in the band, at the import rate during the hold, so it only plans such a hold when the hold is worth more than the loss. Often it will hold at 80% or below, or charge to 97% or above, instead. The predicted cost shown in the plan does not include this loss.

Predbat also never plans an export window shorter than 10 minutes on a Powerwall. The Powerwall takes a couple of minutes to start exporting, so most of a 5 minute export would be lost.

### Manual configuration via Home Assistant integrations

Integration of the Tesla Powerwall follows the approach outlined in [Ed Hull's blog](https://edhull.co.uk/blog/2025-08-24/predbat-docker-tesla).
Ed's setup only covered Predbat controlling charging the Powerwall, the below configuration (thanks @Slee2112) covers both charging and discharging (exporting).

*Note:* This Predbat Tesla configuration has been developed with a Powerwall 3. It may require changes for older Powerwall models. Please raise a GitHub issue with details of any changes you find are required so the documentation can be updated.

 The Predbat Tesla `apps.yaml` configuration was developed using the Tesla Fleet integration, and you can use this, or you can use the Teslemetry integration which provides easier access to Tesla API's, but requires a [Teslemetry subscription](https://teslemetry.com/)

- Install and configure either the Tesla Fleet integration or Teslemetry integration in Home Assistant
- Copy the template [tesla_powerwall.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/tesla_powerwall.yaml) template over the top of your `apps.yaml`, and edit for your system

Exporting with Powerwall is tricky, as there is no built in button as such to do it, you have to trick the Powerwall to export by changing the tariff options using the Tesla API.

In order to do this you firstly need to create an API refresh token.

- Create 8 input_text helpers to hold the Tesla access and refresh security tokens and your Tesla site id. These can be created via the HA UI, or added to `configuration.yaml`:

```yaml
input_text:
  tesla_refresh_token_part1:
    name: "Tesla Refresh Token - Part 1"
    max: 255
    mode: password

  tesla_refresh_token_part2:
    name: "Tesla Refresh Token - Part 2"
    max: 255
    mode: password

  tesla_refresh_token_part3:
    name: "Tesla Refresh Token - Part 3"
    max: 255
    mode: password

  tesla_refresh_token_part4:
    name: "Tesla Refresh Token - Part 4"
    max: 255
    mode: password

  tesla_refresh_token_part5:
    name: "Tesla Refresh Token - Part 5"
    max: 255
    mode: password

  tesla_access_token_part1:
    name: "Tesla Access Token - Part 1"
    max: 255
    mode: password

  tesla_access_token_part2:
    name: "Tesla Access Token - Part 2"
    max: 255
    mode: password

  tesla_access_token_part3:
    name: "Tesla Access Token - Part 3"
    max: 255
    mode: password

  tesla_access_token_part4:
    name: "Tesla Access Token - Part 4"
    max: 255
    mode: password

  tesla_access_token_part5:
    name: "Tesla Access Token - Part 5"
    max: 255
    mode: password

  tesla_energy_site_id:
    name: "Tesla Energy Site ID"
    unit_of_measurement: ""
    icon: mdi:lightning-bolt-outline
```

You then need to obtain an access token for the API. There are two ways - either use the existing Fleet Integration if you have that setup, or manually obtain them.

### Option 1: Tesla Fleet Integration

The Tesla Fleet integration already handles token exchanges for you. You can simply use this token for the REST API calls.

Create a shell command to access the Tesla Fleet token:

```yaml
shell_command:
  get_tesla_fleet_token: >-
    jq -r 'first(.data.entries[] | select(.domain == "tesla_fleet")) | .data.token.access_token' /config/.storage/core.config_entries
```

Now create an automation to populate the access token:

```yaml
- id: refresh_tesla_access_token
  alias: Refresh Tesla Access Token
  description: Sync Tesla Fleet token from HA integration every hour
  triggers:
    - hours: /1
      trigger: time_pattern
    - event: start
      trigger: homeassistant
  actions:
    - action: shell_command.get_tesla_fleet_token
      response_variable: token_response
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part1
      data:
        value: "{{ token_response.stdout[0:250] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part2
      data:
        value: "{{ token_response.stdout[250:500] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part3
      data:
        value: "{{ token_response.stdout[500:750] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part4
      data:
        value: "{{ token_response.stdout[750:1000] }}"
    - action: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part5
      data:
        value: "{{ token_response.stdout[1000:] }}"
  mode: single
```

### Option 2: Another integration

- Consult either the [Tesla Fleet API Documentation](https://developer.tesla.com/docs/fleet-api/authentication/third-party-tokens) or use the [Easy Tesla API Token Generator](https://www.myteslamate.com/tesla-token) to generate an access + refresh token.

- This token needs to be copied, and then split into 4-5 parts (up to 255 characters long), so each part can be copied into the input helpers

- An automation then uses the refresh token to generate an access token valid for 8 hours, and a new refresh token than is valid for ~30 days.<BR>
  Create the following automation using the HA UI or by adding to `configuration.yaml`, the automation triggers an automatic refresh of the access token every 8 hours:

```yaml
automation:
  alias: "Refresh Tesla Access Token"
  description: "Refresh Tesla access token every 8 hours"
  trigger:
    platform: time_pattern
    hours: "/8"
  action:
    - service: rest_command.tesla_refresh_token
      response_variable: tesla_response
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part1
      data:
        value: "{{ tesla_response.content.access_token[0:250] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part2
      data:
       value: "{{ tesla_response.content.access_token[250:500] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part3
      data:
        value: "{{ tesla_response.content.access_token[500:750] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part4
      data:
        value: "{{ tesla_response.content.access_token[750:1000] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_access_token_part5
      data:
        value: "{{ tesla_response.content.access_token[1000:] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part1
      data:
        value: "{{ tesla_response.content.refresh_token[0:250] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part2
      data:
        value: "{{ tesla_response.content.refresh_token[250:500] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part3
      data:
        value: "{{ tesla_response.content.refresh_token[500:750] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part4
      data:
        value: "{{ tesla_response.content.refresh_token[750:1000] }}"
    - service: input_text.set_value
      target:
        entity_id: input_text.tesla_refresh_token_part5
      data:
        value: "{{ tesla_response.content.refresh_token[1000:] }}"
    - service: persistent_notification.create
      data:
        title: "Tesla Tokens Updated"
        message: "Access and refresh tokens have been successfully updated"
      notification_id: "tesla_token_update"
```

### Automations

Whether using Fleet or another method, you will need to create a site ID automation.

Create the following automation using the HA UI or by adding to `configuration.yaml`:

```yaml
automation:
  - alias: "Update Tesla Energy Site ID"
    trigger:
      - platform: homeassistant
        event: start
      - platform: time
        at: "00:00:00"
    action:
      - service: rest_command.tesla_api_get_products
        response_variable: products_response
      - service: input_text.set_value
        target:
          entity_id: input_text.tesla_energy_site_id
        data:
          value: "{{ products_response.content.response[0].energy_site_id }}"
```

- A number of REST commands are required to communicate to the Tesla API's:

    - tesla_refresh_token - automatically regenerates access and refresh tokens,
    - tesla_api_get_products - used to retrieve your Tesla site id,
    - tesla_api_get_current_tariff - retrieves your current Tariff information from the Powerwall,
    - tesla_api_set_export_now_tariff - sets a custom export rate tariff to force the Powerwall to export,
    - tesla_api_set_iog_custom_tariff - returns the Powerwall to the Octopus IOG tariff. Check the rates in the payload match your current tariff rates, or if you are on a different tariff, you will need to customise the REST payload to your tariff details

  In `configuration.yaml` add the following lines:

```yaml
rest_command:
  tesla_refresh_token:
    url: "https://auth.tesla.com/oauth2/v3/token"
    method: POST
    content_type: "application/x-www-form-urlencoded"
    payload: >-
      grant_type=refresh_token&client_id=ownerapi&refresh_token={{
        (states('input_text.tesla_refresh_token_part1') or '') +
        (states('input_text.tesla_refresh_token_part2') or '') +
        (states('input_text.tesla_refresh_token_part3') or '') +
        (states('input_text.tesla_refresh_token_part4') or '') +
        (states('input_text.tesla_refresh_token_part5') or '') }}&scope=openid%20email%20offline_access"

  tesla_api_get_products:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/products"
    method: GET
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') }}

  tesla_api_get_current_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/tariff_rate"
    method: GET
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') }}

  tesla_api_set_export_now_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/time_of_use_settings"
    method: POST
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') }}
      Content-Type: application/json
    payload: >
      {% set now = now() %}
      {% set minute = now.minute %}
      {% set start = now.replace(minute=0) if minute < 30 else now.replace(minute=30) %}
      {% set end = start + timedelta(minutes=60) %}
      {% set ns = namespace(super_off_peak_periods=[]) %}
      {% if start.hour > 0 %}
        {% set ns.super_off_peak_periods = ns.super_off_peak_periods + [{"fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": start.hour, "toMinute": start.minute}] %}
      {% endif %}
      {% if end.hour > 0 %}
        {% set ns.super_off_peak_periods = ns.super_off_peak_periods + [{"fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": end.hour, "fromMinute": end.minute, "toHour": 0, "toMinute": 0}] %}
      {% endif %}
      {
        "tou_settings": {
          "tariff_content_v2": {
            "version": 1,
            "utility": "Octopus Energy",
            "code": "OCTO-IOG-CUSTOM",
            "name": "Octopus IOG (Force Export Now)",
            "currency": "GBP",
            "monthly_minimum_bill": 0,
            "min_applicable_demand": 0,
            "max_applicable_demand": 0,
            "monthly_charges": 0,
            "daily_charges": [
              { "name": "Charge", "amount": 0 }
            ],
            "daily_demand_charges": {},
            "demand_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": { "rates": {} }
            },
            "energy_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": {
                "rates": {
                  "SUPER_OFF_PEAK": 0.07,
                  "ON_PEAK": 0.31
                }
              }
            },
            "seasons": {
              "AllYear": {
                "fromMonth": 1,
                "fromDay": 1,
                "toMonth": 12,
                "toDay": 31,
                "tou_periods": {
                  "SUPER_OFF_PEAK": {
                    "periods": {{ ns.super_off_peak_periods | tojson }}
                  },
                  "ON_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": {{ start.hour }}, "fromMinute": {{ start.minute }}, "toHour": {{ end.hour }}, "toMinute": {{ end.minute }} }
                    ]
                  }
                }
              }
            },
            "sell_tariff": {
              "min_applicable_demand": 0,
              "max_applicable_demand": 0,
              "monthly_minimum_bill": 0,
              "monthly_charges": 0,
              "utility": "Octopus Energy",
              "daily_charges": [
                { "name": "Charge", "amount": 0 }
              ],
              "demand_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": { "rates": {} }
              },
              "energy_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": {
                  "rates": {
                    "SUPER_OFF_PEAK": 0.07,
                    "ON_PEAK": 0.30
                  }
                }
              },
              "seasons": {
                "AllYear": {
                  "fromMonth": 1,
                  "fromDay": 1,
                  "toMonth": 12,
                  "toDay": 31,
                  "tou_periods": {
                    "SUPER_OFF_PEAK": {
                      "periods": {{ ns.super_off_peak_periods | tojson }}
                    },
                    "ON_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": {{ start.hour }}, "fromMinute": {{ start.minute }}, "toHour": {{ end.hour }}, "toMinute": {{ end.minute }} }
                      ]
                    }
                  }
                }
              }
            }
          }
        }
      }

  tesla_api_set_iog_custom_tariff:
    url: "https://fleet-api.prd.eu.vn.cloud.tesla.com/api/1/energy_sites/{{ states('input_text.tesla_energy_site_id') }}/time_of_use_settings"
    method: POST
    headers:
      Authorization: >-
        Bearer {{ (states('input_text.tesla_access_token_part1') or '') +
          (states('input_text.tesla_access_token_part2') or '') +
          (states('input_text.tesla_access_token_part3') or '') +
          (states('input_text.tesla_access_token_part4') or '') +
          (states('input_text.tesla_access_token_part5') or '') }}
      Content-Type: application/json
    payload: >
      {
        "tou_settings": {
          "tariff_content_v2": {
            "version": 1,
            "monthly_minimum_bill": 0,
            "min_applicable_demand": 0,
            "max_applicable_demand": 0,
            "monthly_charges": 0,
            "utility": "Octopus Energy",
            "code": "OCTO-IOG-CUSTOM",
            "name": "Octopus IOG (Custom-restored)",
            "currency": "GBP",
            "daily_charges": [
              { "name": "Charge", "amount": 0 }
            ],
            "daily_demand_charges": {},
            "demand_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": { "rates": {} }
            },
            "energy_charges": {
              "ALL": { "rates": { "ALL": 0 } },
              "AllYear": {
                "rates": {
                  "SUPER_OFF_PEAK": 0.07,
                  "ON_PEAK": 0.29
                }
              }
            },
            "seasons": {
              "AllYear": {
                "fromMonth": 1,
                "fromDay": 1,
                "toMonth": 12,
                "toDay": 31,
                "tou_periods": {
                  "SUPER_OFF_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": 5, "toMinute": 30 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 23, "fromMinute": 30, "toHour": 0, "toMinute": 0 }
                    ]
                  },
                  "ON_PEAK": {
                    "periods": [
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 5, "fromMinute": 30, "toHour": 16, "toMinute": 0 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 16, "fromMinute": 0, "toHour": 19, "toMinute": 0 },
                      { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 19, "fromMinute": 0, "toHour": 23, "toMinute": 30 }
                    ]
                  }
                }
              }
            },
            "sell_tariff": {
              "min_applicable_demand": 0,
              "max_applicable_demand": 0,
              "monthly_minimum_bill": 0,
              "monthly_charges": 0,
              "utility": "Octopus Energy",
              "daily_charges": [
                { "name": "Charge", "amount": 0 }
              ],
              "demand_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": { "rates": {} }
              },
              "energy_charges": {
                "ALL": { "rates": { "ALL": 0 } },
                "AllYear": {
                  "rates": {
                    "SUPER_OFF_PEAK": 0.00,
                    "ON_PEAK": 0.00
                  }
                }
              },
              "seasons": {
                "AllYear": {
                  "fromMonth": 1,
                  "fromDay": 1,
                  "toMonth": 12,
                  "toDay": 31,
                  "tou_periods": {
                    "SUPER_OFF_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 0, "fromMinute": 0, "toHour": 5, "toMinute": 30 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 23, "fromMinute": 30, "toHour": 0, "toMinute": 0 }
                      ]
                    },
                    "ON_PEAK": {
                      "periods": [
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 5, "fromMinute": 30, "toHour": 16, "toMinute": 0 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 16, "fromMinute": 0, "toHour": 19, "toMinute": 0 },
                        { "fromDayOfWeek": 0, "toDayOfWeek": 6, "fromHour": 19, "fromMinute": 0, "toHour": 23, "toMinute": 30 }
                      ]
                    }
                  }
                }
              }
            }
          }
        }
      }
```

- Manually run the two automations to ensure the helper input_texts are all pre-populated before use.

## Victron

There is no Victron inverter type in Predbat yet. A Victron MultiPlus-II or Quattro with a Cerbo GX (Venus OS) running the ESS assistant can still be controlled, using Home Assistant to translate what Predbat wants into Cerbo settings.
Background and the discussion behind this section: [#798](https://github.com/springfall2008/batpred/discussions/798) and [#2846](https://github.com/springfall2008/batpred/issues/2846).

Three working routes have been described by users. Pick one:

| Route | What Predbat drives | Predbat sees | Suits |
| ----- | ------------------- | ------------ | ----- |
| [A. Target SoC](#victron-route-a-target-soc) (template [victron.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/victron.yaml)) | ESS minimum SoC and max charge current, via two helpers | SK base type, target SoC in %, charge rate in A | the simplest set-up; no forced battery export |
| [B. Grid setpoint and ESS limits](#victron-route-b-grid-setpoint-and-ess-limits) | AC power setpoint, ESS max charge and inverter power | a custom type with charge/discharge services | full charge, discharge and freeze modes |
| [C. Follow predbat.status](#victron-route-c-follow-predbatstatus) | AC setpoint, max charge current, max inverter power | its own status, mirrored by Node-RED | those who prefer Node-RED flows |

The idea behind freeze export is the same in all three: **block battery charging and leave everything else open.** The battery then covers the house load, while solar surplus goes to the grid instead of into the battery. Routes A and C do this with the ESS max charge current, route B with the ESS max charge power limit (see the note under route A on why the current may be the safer choice).

Route A is the one the template implements, and is described in full below. Routes B and C were contributed in [#2846](https://github.com/springfall2008/batpred/issues/2846) by their users and are summarised from there.

### Victron: before you start (all routes)

- **ESS mode: Optimised (without BatteryLife)** - `select.gx_device_ess_mode` = `optimized_no_battery_life`. In *Optimised with BatteryLife* the minimum SoC you write is only a lower bound: the Cerbo keeps its own, moving **Active SoC limit** next to it and that is what applies. Your written value reads back unchanged, so nothing looks wrong, but the battery may stop discharging at 75-80% in the evening. Put the Active SoC limit sensor next to the ESS minimum SoC on a dashboard: as long as the two move together, Predbat is in control.
- **Dynamic ESS off** (`select.gx_device_dess_mode`), otherwise two optimisers fight over the same settings.
- **Predbat mode: *Control charge* or *Control charge & discharge*** - not *Control SOC only*. With no charge window to open, *Control SOC only* never sets a charge target and nothing charges ([#4337](https://github.com/springfall2008/batpred/issues/4337)). *Control charge & discharge* is needed for freeze export.
- **Load sensor**: Venus OS assumes the MultiPlus is on L1. On a multi-phase supply with the MultiPlus on another phase, the Victron per-phase consumption figures are wrong (totals are right). Give Predbat a `load_power` you calculate yourself, e.g. grid + PV + battery AC power.
- **Settings stay written.** Whatever Home Assistant writes to the Cerbo stays there when Predbat or Home Assistant stops: a minimum SoC left at 80% means no discharging, a charge current left at 0 means no charging from solar, a setpoint left at 24,000 W means charging from the grid all day. Whichever route you choose, build in a fallback to a safe state when Predbat stops calculating (route A below shows one).

### Victron route A: target SoC

On a Victron ESS the **minimum SoC is also the charge target**. Raise it above the current SoC and the MultiPlus charges from the grid up to that level and holds it; lower it and the battery may discharge again. No charge schedule needs to be enabled on the Cerbo for this. Predbat only has to write one percentage, plus a charge current of 0 for freeze export.

#### Victron route A: apps.yaml

Copy [victron.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/victron.yaml) over your `apps.yaml` and edit it for your system. The key points:

- `inverter_type: SK` - borrowed because the Sunsynk capability profile matches a Victron ESS (no charge or discharge window, target SoC only, charge control in amps). It does not mean Predbat thinks you have a Sunsynk.
- An `inverter:` block that turns **`support_charge_freeze` and `support_discharge_freeze`** back on. The SK profile has both disabled, and Predbat then switches freeze charge and freeze export off every cycle, whatever you set in Home Assistant. The only trace is in the log: *Inverter does not support discharge freeze - disabled*. Check the log for that line after every Predbat update.
- `charge_limit`, `timed_charge_current` and `timed_discharge_current` point at **helpers, not at the Cerbo**. Predbat's `reset_inverter()` writes a target of 100% on every start and every change of `select.predbat_mode` or `switch.predbat_set_read_only`. On most inverters that means "may charge to 100%"; on a Victron it means "never go below 100%". Predbat overwrites it within the same cycle, so with a short delay in between it never reaches the Cerbo.
- `battery_min_soc` set to the same floor as your ESS settings. Predbat clamps every target to it; the default is 4%.
- Power limits (`battery_rate_max`, `inverter_limit`) as literal watts.

Create these helpers (Settings, Devices & services, Helpers, Number):

| Helper | Range | Step | Written by | Read by |
| ------ | ----- | ---- | ---------- | ------- |
| `input_number.predbat_target_soc` | 0-100 | 1 | Predbat (`charge_limit`) | the target SoC automation below |
| `input_number.predbat_charge_current_request` | 0-200 | 1 | Predbat (`timed_charge_current`) | the charge current automation below |
| `input_number.predbat_discharge_current_request` | 0-200 | 1 | Predbat (`timed_discharge_current`) | nothing, it only has to exist |

#### Victron route A: is Predbat running?

The automations below only pass Predbat's values to the Cerbo while Predbat is actually calculating, and fall back to a safe state otherwise. Create a template sensor helper (Settings, Devices & services, Helpers, Template, Sensor) called **Predbat state**, giving `sensor.predbat_state`:

```jinja
{%- set s = states.predbat.status -%}
{%- set ls = as_datetime(states('predbat.last_started')) -%}
{%- if s is none or ls is none -%}unknown
{%- elif s.last_updated < ls -%}{{ 'stalled' if (now() - ls).total_seconds() > 900 else 'restarting' }}
{%- elif (now() - s.last_updated).total_seconds() > 900 -%}stalled
{%- else -%}ready
{%- endif -%}
```

- **ready** - `predbat.status` was updated after the last start (the first cycle has finished) and is less than 15 minutes old. It is updated every cycle (5 minutes), so 15 minutes is three missed cycles.
- **restarting** - Predbat has started but not finished a cycle.
- **stalled** - no update for 15 minutes, or a restart that has not finished a cycle within 15 minutes.
- **unknown** - the `predbat.*` entities do not exist. Predbat creates them over the API, so they are missing for a short while after a Home Assistant restart.

#### Victron route A: target SoC to ESS minimum SoC

Copies the target to the Cerbo once it has been stable for a minute, which keeps the transient 100% from `reset_inverter()` away. It rewrites the value every 5 minutes (writing the same value is harmless), so a missed trigger or a restart cannot leave a wrong value behind. Clamped between 10 and 100: change both numbers to your own floor.

```yaml
alias: Predbat target SoC to Victron ESS minimum SoC
description: Translates Predbat's target SoC into the Cerbo ESS minimum SoC, with a safe state when Predbat is not running
mode: queued
max: 10
triggers:
  - trigger: state
    entity_id: input_number.predbat_target_soc
    for:
      minutes: 1
  - trigger: time_pattern
    minutes: /5
  - trigger: state
    entity_id: sensor.predbat_state
    to:
      - restarting
      - stalled
      - unavailable
      - unknown
  - trigger: state
    entity_id: sensor.predbat_state
    to: ready
    for:
      minutes: 1
  - trigger: state
    entity_id: sensor.predbat_state
    to: unknown
    for:
      minutes: 15
actions:
  - choose:
      - alias: Predbat entities missing for 15 minutes - release the battery
        conditions:
          - condition: state
            entity_id: sensor.predbat_state
            state: unknown
            for:
              minutes: 15
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_min_soc_limit
            data:
              value: 10
      - alias: Predbat entities not back yet (e.g. after an HA restart) - keep the last value
        conditions:
          - condition: state
            entity_id: sensor.predbat_state
            state: unknown
        sequence:
          - stop: Waiting for Predbat
      - alias: Predbat restarting or stalled - release the battery
        conditions:
          - condition: not
            conditions:
              - condition: state
                entity_id: sensor.predbat_state
                state: ready
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_min_soc_limit
            data:
              value: 10
      - alias: Ready for less than a minute, or target not yet stable - wait
        conditions:
          - condition: or
            conditions:
              - condition: not
                conditions:
                  - condition: state
                    entity_id: sensor.predbat_state
                    state: ready
                    for:
                      minutes: 1
              - condition: template
                value_template: "{{ (now() - states.input_number.predbat_target_soc.last_changed).total_seconds() < 60 }}"
        sequence:
          - stop: Not stable yet
    default:
      - action: number.set_value
        target:
          entity_id: number.gx_device_ess_min_soc_limit
        data:
          value: "{{ [[states('input_number.predbat_target_soc') | float(10) | round(0) | int, 10] | max, 100] | min }}"
```

If your ESS is not in *Optimised (without BatteryLife)*, the Cerbo may silently ignore values that are not a multiple of 5. Fix the ESS mode rather than rounding (see above).

#### Victron route A: freeze export through the charge current

During a freeze slot Predbat writes 0 to `timed_charge_current`. This automation sets `number.gx_device_ess_max_charge_current` to 0 for that, and to -1 (unlimited) for any other value. The amp value itself is deliberately not passed on: Predbat derives it from `battery_rate_max` and the battery voltage, which would throttle normal charging slightly below what the charger can do.

Why the charge **current** and not `number.gx_device_ess_max_charge_power_limit`: on the system this was tested on (AC-coupled PV), the charge power limit at 0 still let the battery take 285 W of solar surplus; the charge current limit at 0 brought it down to 26 W within a minute. Check with a meter on your own system.

```yaml
alias: Predbat charge current to Victron max charge current
description: Translates Predbat's freeze (charge current 0) into the Cerbo max charge current, with a safe state when Predbat is not running
mode: queued
max: 10
triggers:
  - trigger: state
    entity_id: input_number.predbat_charge_current_request
    for:
      seconds: 30
  - trigger: time_pattern
    minutes: /5
  - trigger: state
    entity_id: sun.sun
    to: below_horizon
    id: sunset
  - trigger: state
    entity_id: sensor.predbat_state
    to:
      - restarting
      - stalled
      - unavailable
      - unknown
  - trigger: state
    entity_id: sensor.predbat_state
    to: ready
    for:
      seconds: 30
  - trigger: state
    entity_id: sensor.predbat_state
    to: unknown
    for:
      minutes: 15
actions:
  - choose:
      - alias: Sunset - always release (daily safety net)
        conditions:
          - condition: trigger
            id: sunset
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_max_charge_current
            data:
              value: -1
      - alias: Predbat entities missing for 15 minutes - release
        conditions:
          - condition: state
            entity_id: sensor.predbat_state
            state: unknown
            for:
              minutes: 15
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_max_charge_current
            data:
              value: -1
      - alias: Predbat entities not back yet - keep the last value
        conditions:
          - condition: state
            entity_id: sensor.predbat_state
            state: unknown
        sequence:
          - stop: Waiting for Predbat
      - alias: Predbat restarting or stalled - release
        conditions:
          - condition: not
            conditions:
              - condition: state
                entity_id: sensor.predbat_state
                state: ready
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_max_charge_current
            data:
              value: -1
      - alias: Ready for less than 30 seconds, or value not yet stable - wait
        conditions:
          - condition: or
            conditions:
              - condition: not
                conditions:
                  - condition: state
                    entity_id: sensor.predbat_state
                    state: ready
                    for:
                      seconds: 30
              - condition: template
                value_template: "{{ (now() - states.input_number.predbat_charge_current_request.last_changed).total_seconds() < 30 }}"
        sequence:
          - stop: Not stable yet
      - alias: Freeze - block charging
        conditions:
          - condition: numeric_state
            entity_id: input_number.predbat_charge_current_request
            below: 1
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_max_charge_current
            data:
              value: 0
      - alias: No freeze - unlimited
        conditions:
          - condition: numeric_state
            entity_id: input_number.predbat_charge_current_request
            above: 0
        sequence:
          - action: number.set_value
            target:
              entity_id: number.gx_device_ess_max_charge_current
            data:
              value: -1
```

Measured end to end (Predbat v9.3.3, 1 October 2026): Predbat entered *Freeze exporting* at 10:05:14, the max charge current went to 0 at 10:06:00; Predbat returned to *Demand* at 10:25:13 and the current went back to -1 at 10:25:43.

#### Victron route A: Predbat settings

- To plan freeze export: *Control charge & discharge*, **switch.predbat_set_export_freeze** on, and optionally **switch.predbat_export_more_solar** on.
- To prevent forced battery export (for example when your export tariff only pays a bonus on solar): set **input_number.predbat_metric_min_improvement_export** high (e.g. 50) and keep **input_number.predbat_metric_min_improvement_export_freeze** low (e.g. 0.1). Forced export then has to gain more than that per slot before it is planned. This is an economic threshold, not a lock.
- **Do not use switch.predbat_set_read_only** on this route: entering read-only runs `reset_inverter()`, which writes a 100% target ([#5303](https://github.com/springfall2008/batpred/issues/5303)). To stop Predbat steering, turn the two automations off instead.

#### Victron route A: known limitations

- [#5303](https://github.com/springfall2008/batpred/issues/5303) - `reset_inverter()` writes a 100% target, which on a Victron is a minimum. The one-minute delay in the automation above keeps it from the Cerbo.
- [#5302](https://github.com/springfall2008/batpred/issues/5302) - freeze export with the battery at exactly 100% calls `discharge_stop_service` instead of `discharge_freeze_service`. This route does not use the services, so it is not affected (the charge current of 0 is written as normal); it matters if you build a route on the freeze services.
- Predbat cannot write the ESS minimum SoC as a reserve; `reserve` in `apps.yaml` only tells Predbat where the floor is.
- `sensor.gx_device_dc_battery_state` flips between charging and idle every few seconds around zero power; do not use it as a "battery is charging" indicator.

### Victron route B: grid setpoint and ESS limits

Described by @Lanmate in [#2846](https://github.com/springfall2008/batpred/issues/2846) (Cerbo GX, MultiPlus-II 48/15000, AC-coupled PV, Victron GX entity names) and reported working in all modes. Predbat uses a custom inverter type with `charge_start_service`, `charge_stop_service`, `charge_freeze_service`, `discharge_start_service`, `discharge_stop_service` and `discharge_freeze_service`, each calling a script or automation that sets three values. Inverter mode stays *On* and the ESS mode *Optimised (without BatteryLife)* throughout.

| Mode | Service | `number.gx_device_ac_power_setpoint` | `..._ess_max_charge_power_limit` | `..._ess_max_inverter_power_limit` |
| ---- | ------- | ------------------------------------ | -------------------------------- | ---------------------------------- |
| Demand | charge / discharge stop | 0 (or a small positive value) | -1 | -1 |
| Charging | charge start | your supply limit, e.g. 24000 | -1 | -1 |
| Exporting | discharge start | minus your export limit, e.g. -8500 | -1 | -1 |
| Freeze charging | charge freeze | 0 | -1 | 0 |
| Freeze exporting | discharge freeze | 0 | 0 | -1 |

Avoid switching the inverter mode to *Charger only* or *Inverter only* for these modes: *Charger only* leaves the house without power if the grid fails, and each mode change switches relays in the inverter. For freeze exporting, see the note under route A about charge current versus charge power: on some systems a max charge **power** of 0 does not stop charging from AC-coupled solar.

### Victron route C: follow predbat.status

Described by @WesSec in [#2846](https://github.com/springfall2008/batpred/issues/2846): Predbat writes nothing to the inverter, and a Node-RED flow reads `predbat.status` and sets three values. This route does not touch the ESS minimum SoC.

| predbat.status | AC setpoint | Max charge current | Max inverter power |
| -------------- | ----------- | ------------------ | ------------------ |
| Charging | e.g. 24000 W | charge limit | 0 |
| Hold battery | e.g. 50 W | charge limit | 0 |
| Exporting | minus export limit | 0 | discharge limit |
| Freeze exporting | e.g. 50 W | 0 | discharge limit |
| Demand / anything else | e.g. 50 W | charge limit | discharge limit |

Charging is not stopped at a target SoC; Predbat's next calculation changes the status instead. This route allows for more extensive integration, for instance lowering the charge and discharge limits on battery temperature and passing them to Predbat through the [manual API](manual-api.md), so the plan matches the real limits.

## I want to add an unsupported inverter to Predbat

- First copy one of the template configurations that is close to your system and try to configure it to match the sensors you have
- Create a GitHub ticket for support and add what you know to the ticket
- Then find out how to control your inverter inside Home Assistant, ideally share any automation you have to control the inverter
- You can create a new inverter type in `apps.yaml` and change the options as to which controls it has.
  A new type starts as a copy of the GivEnergy (`GE`) definition, so most options you leave out take the GivEnergy value (**rate_step_percent_of_capacity** is the exception: it defaults to 0) - set every option in the template below rather than only the ones you want to change
- You **must** set [inverter_type in apps.yaml](apps-yaml.md#inverter_type) with a custom name ('MINE' in the example below) - if you do not do this then Predbat stops with an error, as
  inverter_type has no default unless a component configures the inverter automatically
- Configure Predbat with the appropriate Home Assistant services to start charges and discharges, etc.
- If your inverter doesn't expose a sensor for its power limits, set them as **literal watt values** in `apps.yaml` (e.g. `inverter_limit: 5000` not `inverter_limit: 5`). Predbat's unit auto-conversion only fires for sensor references — literal values are taken as watts regardless. See [Inverter control configurations](apps-yaml.md#inverter-control-configurations) for the full list of affected keys.

The following template can be used as a starting point:

```yaml
  inverter_type: MINE
  inverter:
    name: "MINE"
    has_mqtt_api: False
    output_charge_control: "power"
    charge_control_immediate: False
    current_dp: 1
    charge_discharge_with_rate: False
    has_charge_enable_time: False
    has_discharge_enable_time: False
    has_target_soc: False
    target_soc_used_for_discharge: True
    has_reserve_soc: False
    has_timed_pause: False
    time_button_press: False
    support_charge_freeze: False
    support_discharge_freeze: False
    has_ge_inverter_mode: False
    has_idle_time: False
    has_time_window: False
    charge_time_format: "S"
    charge_time_entity_is_option: False
    can_span_midnight: False
    clock_time_format: "%Y-%m-%d %H:%M:%S"
    num_load_entities: 1
    soc_units: "%"
    write_and_poll_sleep: 2

  # Services to control charging/discharging
  charge_start_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Charge from Solar Power and Grid"
  charge_stop_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Charge from Solar Power"
  discharge_start_service:
    service: select.select_option
    entity_id: "select.solaredge_i1_storage_command_mode"
    option: "Maximize Self Consumption"
```

## Inverter control options

The following options are supported per inverter. A custom inverter type starts as a copy of the GivEnergy (`GE`) definition, so an option you do not set takes the GivEnergy value, except **rate_step_percent_of_capacity**, which defaults to 0.

### has_mqtt_api

When True the Home Assistant MQTT API will be used to issue control messages for the inverter

The MQTT/publish service is used with the topic as defined by **mqtt_topic** in `apps.yaml`

Messages will be sent through these controls:

Values that are updated:

- **topic**/set/reserve - payload=reserve
- **topic**/set/charge_rate - payload=new_rate
- **topic**/set/discharge_rate - payload=new_rate
- **topic**/set/target_soc - payload=target_soc

These three messages change between battery charge/discharge and auto (demand) mode:

- **topic**/set/charge - payload=charge_rate
- **topic**/set/discharge - payload=discharge_rate
- **topic**/set/auto - payload=true

### Service API

Predbat calls a Home Assistant service to control the inverter whenever that service is defined in `apps.yaml`; there is no option to turn this on. Some templates still set `has_service_api` and `has_rest_api`; Predbat ignores both.

For each service you wish to use it must be defined in `apps.yaml`.

There are two ways to define a service, the basic mode:

```yaml
  charge_start_service: my_service_name_charge
```

Will call `my_service_name_charge` for the charge start service.

Or the custom method where you can define all the parameter values passed to the service and use the default values from the template, or define your own:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
      charge_start_time: "{charge_start_time}"
      charge_end_time: "{charge_end_time}"
```

You can also call more than one service e.g:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
    - service: switch.turn_off
      entity_id: switch.tsunami_charger
```

If you need to address the entity using Home Assistant's `target` syntax (e.g. copying an example from an
automation) rather than a flat `entity_id`, that's supported too:

```yaml
  charge_start_service:
    - service: input_boolean.turn_on
      target:
        entity_id: input_boolean.predbat_charge_start
```

`target` is the only key handled specially: it is pulled out and sent to Home Assistant as its own top-level
field. Every other key (`entity_id`, `device_id`, `option`, etc.) continues to be sent as part of the service
data, as before.

Note: By default the service will only be called once until things change, e.g. **charge_start_service** will be called once and then won't be called again until **charge_stop_service** stops the charge.
If however, you want the service to be called on each Predbat run then you should set **repeat** to True for the given service e.g:

```yaml
  charge_start_service:
    - service: my_charge_start_service
      device_id: "{device_id}"
      power: "{power}"
      soc: "{target_soc}"
      repeat: True
```

#### charge_start_service

Called to start a charge

The default options passed in are:

- device_id - as defined in `apps.yaml` by **device_id**
- target_soc - The SoC to charge to
- power - The charge power Predbat has set for this cycle, in watts, including a low power charge: read back from **charge_rate_percent** or a **charge_rate** entity. With `output_charge_control: "power"` and neither set (a plain number in **charge_rate** does not count), it is the rate Predbat last set, provided **charge_start_service** or **charge_freeze_service** sends `{power}` (the maximum, after any inverter limit, until Predbat sets one after a restart)
- charge_start_time - Start time for the charge
- charge_end_time - End time for the charge

#### charge_freeze_service

If defined will be called for freeze charge, otherwise, charge_start_service is used for freeze charge also.

Predbat also calls it to hold the battery once a charge reaches its target SoC, except at a 100% target. There it keeps calling charge_start_service and leaves the battery to stop accepting charge when full, because the SoC Predbat reads is rounded and would show 100% while the battery is still topping up.

Note that **switch.predbat_set_charge_freeze** must be turned on for Predbat to plan Freeze Charge activity, and as this is an expert mode option, Predbat's [Expert Mode](customisation.md#expert-mode) must be turned on first.

#### charge_stop_service

Called to stop a charge

- device_id - as defined in `apps.yaml` by **device_id**

#### discharge_start_service

Called to start a discharge

The default options passed in are:

- device_id - as defined in `apps.yaml` by **device_id**
- target_soc - The SoC to discharge to
- power - The discharge power Predbat has set for this cycle, in watts: read back from **discharge_rate_percent** or a **discharge_rate** entity. With `output_charge_control: "power"` and neither set (a plain number in **discharge_rate** does not count), it is the rate Predbat last set, provided **discharge_start_service** or **discharge_freeze_service** sends `{power}` (the maximum, after any inverter limit, until Predbat sets one after a restart)

#### discharge_freeze_service

If defined will be called for Discharge freeze, otherwise, discharge_start_service is used for freeze discharge also.

#### discharge_stop_service

Called to stop a discharge, if not set then **charge_stop_service** will be used instead

- device_id - as defined in `apps.yaml` by **device_id**

### output_charge_control

Controls what charge control units are to be used when starting charging. Set to "power", "current" or "none".

When set to "power", Predbat will use the inverter sensors configured as **charge_rate** and **discharge_rate** in `apps.yaml` to set the inverter charge/discharge power levels. These inverter sensors must be in watts.

When set to "current", Predbat will use the inverter sensors configured as  **timed_charge_current** and **timed_discharge_current** in `apps.yaml` to set the inverter charge/discharge current levels. These inverter sensors must be in amps.<BR>
Additionally if you are using "current" control for your inverter you must set **battery_voltage** in `apps.yaml` to your nominal maximum battery voltage (NB: not the current battery voltage)
as Predbat will use this to convert its output commands from watts to amps for the inverter.

### charge_control_immediate

When True, the inverter uses **timed_charge_current** and **timed_discharge_current** in `apps.yaml` to control charging and discharging by setting current levels directly, instead of following a time-based plan.

### current_dp

Sets the number of decimal places to be used when setting the current in Amps, which should be 0 or 1.

### charge_discharge_with_rate

When True, the inverter requires that when charging the discharge rate must set be 0; and vice-versa, when discharging the charge rate must be set to 0.

When False, the charge/discharge rate does not have to change.

### has_charge_enable_time

When True, Predbat uses the **scheduled_charge_enable** switch configured in `apps.yaml` to enable/disable timed charging on the inverter.

### has_discharge_enable_time

When True, Predbat uses the **scheduled_discharge_enable** switch configured in `apps.yaml` to enable/disable timed discharging on the inverter.

### has_target_soc

When True, Predbat uses the **charge_limit** sensor configured in `apps.yaml` to set the target charge SoC % setting for the inverter. The charge limit is the limit that the inverter will charge the battery up to.
When False, charging will be turned on and off by Predbat rather than the inverter doing it based on the target SoC %.

### target_soc_used_for_discharge

When True, Predbat will use the **charge_limit** sensor configured in `apps.yaml` to control the target discharge SoC% for the inverter.

When False, Predbat will not adjust the **charge_limit** sensor when discharging.

### has_reserve_soc

When True, Predbat uses the **reserve** sensor configured in `apps.yaml` to set the discharge reserve SoC % for the inverter. The reserve SoC is the target % to discharge the battery down to.
When False, discharging will be turned on and off by Predbat rather than the inverter doing it based on discharge SoC %.

### has_timed_pause

When True, Predbat uses the **pause_mode** and optional **pause_start_time** and **pause_end_time**  settings in `apps.yaml` to pause the inverter from charging and discharging the battery. This setting is for GivEnergy systems only right now.

### time_button_press

When True, the inverter requires a button press to update the inverter registers from the Home Assistant values.

The `apps.yaml` setting **charge_discharge_update_button** is the entity name of the button that Predbat will "push" to update the inverter registers.

### support_charge_freeze

When True, the inverter supports charge freeze modes.

### support_discharge_freeze

When True, the inverter supports discharge freeze modes.

### support_feedin_first

When True, the inverter's Freeze Export is a genuine "Feed-in First" mode - it prioritises house load,
then grid export, and only puts what is left into the battery. Predbat then models solar above your
export limit as charging the battery rather than being clipped and lost.

Optional and defaults to False, because most inverters implement Freeze Export by simply disabling
charging, so that surplus really is clipped - modelling recapture on those would credit the battery
with energy it never receives. Only set it True for hardware where Freeze Export selects an
export-first work mode: FoxESS and FoxCloud, and the SolisCloud ("Feed-in priority"), SolaxCloud
("Feed-in"), SunsynkCloud and DeyeCloud ("Selling First") integrations.

Recapture is additionally gated on the `apps.yaml` setting
[inverter_can_charge_during_export](apps-yaml.md#inverter_can_charge_during_export), so setting that
to `false` disables it regardless.

### has_ge_inverter_mode

When True, the inverter supports the GivEnergy inverter modes (ECO, Timed Export etc).

### has_ge_eco_toggle

Optional, defaults to False. When True, the inverter has a GivEnergy-style Eco on/off switch instead of a mode selector: **inverter_mode** in `apps.yaml` must be a switch (or an input_boolean), which Predbat turns off to export and on otherwise.

### has_idle_time

When True, the inverter has an idle time register which must be set to the start and end times for Eco mode.  **idle_start_time** and **idle_end_time** must be configured in `apps.yaml` to the appropriate inverter controls. No built-in inverter type uses it: a GivEnergy EMS used to, through its discharge slot 1, but that slot must stay 00:00-23:59.

### has_time_window

Not currently used by Predbat: setting it to True or False makes no difference to which entities Predbat writes, and
in particular it does not stop Predbat writing the charge and discharge start and end times.

**set_charge_window** and **set_discharge_window** are not `apps.yaml` options either. If you add them to `apps.yaml`
they are ignored, even when set to `false`. Whether Predbat writes the charge and discharge windows is decided by the
[Predbat mode](customisation.md#predbat-mode) alone: Control charge writes the charge window, Control charge & discharge
writes both, and Monitor and Control SoC only write neither (except to reset them when the Predbat mode or the read-only switch is changed).

On an inverter with **has_discharge_enable_time** set to False, a discharge window that is turned off is written as
00:00:00 - 00:00:00, and likewise a charge window that is turned off when **has_charge_enable_time** is False. See the warning in the [apps.yaml schedule settings](apps-yaml.md#schedule) on why you should not map the
window times to your inverter's real time entities when it is controlled through services or a script.

### charge_time_format

This setting is used to control what format of charge and discharge times the inverter requires.

When set to "HH:MM:SS", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** in `apps.yaml`.

The format of these entities depends on **charge_time_entity_is_option** as defined below.

When set to "H M", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_start_hour**, **charge_start_minute**, **charge_end_hour**, **charge_end_minute**,
**discharge_start_hour**,  **discharge_start_minute**, **discharge_end_hour** and **discharge_end_minute** in `apps.yaml`.

These entities are used to set the start and end hours and minutes of charges and discharges.

When set to "H:M-H:M", Predbat will control the inverter charge/discharge start and end times by setting the entities defined by **charge_time** and **discharge_time** in `apps.yaml`.
The entities take a single time range value in the format "*start hour*:*start minute*-*end hour*:*end minute*"

Any other value (the built-in service-controlled types use "S") means the inverter has no charge or discharge time entities of its own.
With any format other than "HH:MM:SS", Predbat creates its own **charge_start_time**, **charge_end_time**, **discharge_start_time** and **discharge_end_time** entities to keep track of its windows if they are not set in `apps.yaml`; on a service-controlled inverter, leave them unset (see the warning above).

### charge_time_entity_is_option

When True, **charge_start_time** **charge_end_time** **discharge_start_time** and **discharge_end_time** are all option selectors for time in the format HH:MM:SS (e.g. 12:23:00) where seconds are always 00.

When False, these entities are all number values.

### can_span_midnight

When True, start and end times for charge and discharge can span midnight e.g. 23:00:00 - 01:00:00 is a 2-hour slot.

When False, start and end times can't span midnight and Predbat will control the inverter with separate charges/discharges up to and then after midnight if required by the plan.

An individual inverter can also be restricted by giving its **charge_start_time** entity a `can_span_midnight` attribute set to `false`. This applies to that inverter only, so one device can be same-day while others of the same type still span midnight. The attribute can only restrict: setting it to `true` does not override an inverter type that cannot span midnight.

### clock_time_format

Defines the time format of the inverter clock setting **inverter_time** in `apps.yaml`

### num_load_entities

Enables you to define additional house load power sensors in `apps.yaml` in addition to the default **load_power** sensor.  e.g. if set to 2 then Predbat will additionally use **load_power_1** and **load_power_2** settings in `apps.yaml`.
This setting might be required for 3-phase inverters.

### soc_units

Defines the units of the SoC setting (currently not used), it defaults to "%".

### write_and_poll_sleep

Sets the number of seconds between polls of inverter settings.

### rate_step_percent_of_capacity

Optional, defaults to 0. Set it when the inverter stores its charge and discharge rates in steps of this percentage of nominal battery capacity (the built-in GivEnergy `GE` type uses 1).
Predbat then accepts a rate read-back up to one step *below* the rate it wrote, rather than re-writing it every cycle. A read-back above the rate written still has to be within 5% of the rate ceiling, so this suits an inverter that rounds its rates down.

### reserve_above_soc_charges_from_grid

Optional, defaults to False. Set it True when setting the reserve above the battery's current SoC makes the inverter charge from the grid to reach it (a Tesla Powerwall does this, even with grid charging disallowed).
Predbat then holds the battery with a reserve no higher than the current SoC, rather than one percent above the target, so a hold does not turn into a grid import.

### reserve_full_only_above_80

Optional, defaults to False, and only has an effect together with **reserve_above_soc_charges_from_grid**. Set it True when the inverter honours no reserve between 80% and 100% (a Tesla Powerwall). Above 80%, a hold that must not discharge at all (for example while a car is charging) then asks for a 100% reserve, accepting a top-up from the grid.

### reserve_via_discharge_rate

Optional, defaults to False. For an inverter with no reserve setting (**has_reserve_soc** False) on which a discharge rate of zero stops the battery discharging but still lets solar charge it (Sigenergy).
When True, Predbat holds the battery at the reserve by setting the discharge rate to zero as the SoC nears it, instead of letting the inverter discharge down to its own cut-off.

### min_export_minutes

Optional, defaults to 5. The shortest export window, in minutes, that the inverter can act on. Predbat never plans an export window shorter than this, and with several inverters the largest value applies. The built-in Tesla Powerwall `TESLA` type uses 10, because a Powerwall takes a couple of minutes to start exporting (#6434).

<!-- markdownlint-enable MD046 -->
