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

Additionally, if your inverter type is not listed, you can create a [custom inverter definition for Predbat](inverter-custom.md#i-want-to-add-an-unsupported-inverter-to-predbat).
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
   | [DEYE Cloud](#deye-cloud) | Predbat | See [apps.yaml](apps-yaml-inverter.md#deye-cloud-api) |
   | [Enphase Cloud](#enphase-cloud) | Predbat | [enphase_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/enphase_cloud.yaml) |
   | [Fox](#fox) | [Foxess](https://github.com/nathanmarlor/foxess_modbus/) | [fox.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/fox.yaml) |
   | [Fox Cloud](#fox-cloud) | Predbat | [fox_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/fox_cloud.yaml) |
   | [Fronius GEN24](inverter-fronius.md#fronius-gen24) | [Fronius](https://www.home-assistant.io/integrations/fronius/) + [fronius-modbus-control](https://github.com/knackerbrot/fronius-modbus-control) | [fronius.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/fronius.yaml) |
   | [GoodWe](#goodwe) | [GoodWe Inverter](https://github.com/mletenay/home-assistant-goodwe-inverter) | [goodwe.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/goodwe.yaml) |
   | [Growatt Cloud OpenAPI](#growatt-cloud-openapi) | Predbat built-in | Configured by Predbat.com OAuth setup |
   | [Growatt with Solar Assistant](#growatt-with-solar-assistant) | [Solar Assistant](https://solar-assistant.io/help/home-assistant/setup) | [spa.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solar_assistant_growatt_spa.yaml) or [sph.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solar_assistant_growatt_sph.yaml) |
   | [Hanchu ESS Cloud](#hanchu-ess-cloud) | Predbat | [hanchu.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/hanchu.yaml) |
   | [Huawei](#huawei) | [Huawei Solar](https://github.com/wlcrs/huawei_solar) | [huawei.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/huawei.yaml) |
   | [Indevolt Battery](#indevolt-battery) | [Indevolt](https://www.home-assistant.io/integrations/indevolt/) | [indevolt.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/indevolt.yaml) |
   | [Indra V2H / V2G](#indra-v2h-v2g) | [ha-indrav2h](https://github.com/creatingwake/ha-indrav2h) | [indra_v2h.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/indra_v2h.yaml) |
   | [Kostal Plenticore](inverter-kostal.md#kostal-plenticore) | [Kostal Plenticore](https://www.home-assistant.io/integrations/kostal_plenticore) | [kostal.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/kostal.yaml) |
   | [LuxPower](inverter-luxpower.md#luxpower) | [LuxPython](https://github.com/guybw/LuxPython_DEV) | [luxpower.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/luxpower.yaml) |
   | [Predbat Gateway](#predbat-gateway) | Predbat built-in | Configured when the Gateway is paired through Predbat.com |
   | [SigEnergy](inverter-sigenergy.md#sigenergy-sigenstor) | [SigEnergy](https://github.com/TypQxQ/Sigenergy-Local-Modbus) | [sigenergy_sigenstor.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_sigenstor.yaml) |
   | [SigEnergy Cloud](inverter-sigenergy.md#sigenergy-cloud) | Predbat built-in | [sigenergy_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sigenergy_cloud.yaml) |
   | [Sofar inverters](#sofar-inverters) | [Sofar MQTT integration](https://github.com/cmcgerty/Sofar2mqtt) | [sofar.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar.yaml) |
   | [Sofar HYD with Solarman Modbus](#sofar-hyd-with-solarman-modbus) | [Solarman](https://github.com/davidrapan/ha-solarman) | [sofar_modbus.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sofar_modbus.yaml) |
   | [SolarEdge inverters](#solaredge-inverters) | [Solaredge Modbus Multi](https://github.com/WillCodeForCats/solaredge-modbus-multi) | [solaredge.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solaredge.yaml) |
   | [Solax Cloud](inverter-solax.md#solax-cloud) | Predbat | [solax_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solax_cloud.yaml) |
   | [Solax Gen2 inverters](inverter-solax.md#solax-gen2-inverters) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [solax_gen2.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_gen2.yaml) |
   | [Solax Gen4 inverters](inverter-solax.md#solax-gen4-inverters) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus)<BR>in Modbus Power Control Mode | [solax_sx4.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/solax_sx4.yaml) |
   | [Solis Cloud](#solis-cloud) | Predbat | [solis_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solis_cloud.yaml) |
   | [Solis Hybrid inverters (Firmware before FB00)](#solis-inverters-before-fb00) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [ginlong_solis.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ginlong_solis.yaml) |
   | [Solis Hybrid inverters (Firmware FB00 and later)](#solis-inverters-fb00-or-later) | [Solax Modbus integration](https://github.com/wills106/homeassistant-solax-modbus) | [ginlong_solis_fb00.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/ginlong_solis_fb00.yaml) |
   | [Solis Local](#solis-local) | [Pho3niX90's Modbus integration](https://github.com/Pho3niX90/solis_modbus) | [solis_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/refs/heads/main/templates/solis_local.yaml) |
   | [Sungrow SH inverters](#sungrow-sh-inverters) | [Sungrow SHx Modbus](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant) | [sungrow_sh.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sungrow_sh.yaml) |
   | [Sunsynk Cloud](inverter-sunsynk.md#sunsynk-cloud) | Predbat | See [apps.yaml](apps-yaml-inverter.md#sunsynk-cloud-api) |
   | [SunSynk](inverter-sunsynk.md#sunsynk) | [Sunsynk](https://github.com/kellerza/sunsynk) | [sunsynk.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sunsynk.yaml) |
   | [Tesla Powerwall](inverter-tesla.md#tesla-powerwall) | [Tesla Fleet](https://www.home-assistant.io/integrations/tesla_fleet) or [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) | [tesla_powerwall.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/tesla_powerwall.yaml) |
   | [Tesla Powerwall via Teslemetry component (beta)](inverter-tesla.md#teslemetry-component-beta) | Predbat built-in | [teslemetry.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry.yaml) |
   | [Tesla Powerwall via Teslemetry local control](inverter-tesla.md#teslemetry-local-control) | [Teslemetry](https://www.home-assistant.io/integrations/teslemetry) paired with the local Powerwall gateway | [teslemetry_local.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/teslemetry_local.yaml) |
   | [Victron](inverter-victron.md#victron) | [Victron GX](https://www.home-assistant.io/integrations/victron_gx/) | [victron.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/victron.yaml) |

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

- "Inverter Discharge Power Percentage" is set to 100. If you do wish to set a lower discharge rate then its recommended that instead you set [inverter_limit_discharge in apps.yaml](apps-yaml-inverter.md#inverter-control-configurations) to the rate

- "Battery Cutoff % Limit" is set to 4

- "Enable AC Charge Upper Limit' is enabled (if you have this option)

- That charge slot 2 (or more) are disabled (as Predbat only uses slot1)

- That discharge slot 2 (or more) are disabled  (as Predbat only uses slot1)

5. Specific Predbat configuration requirements for certain GivEnergy equipment

The rest of the [Predbat installation instructions](install.md) should now be followed,
but its worth highlighting that there are a few specific settings that should be set for certain GivEnergy equipment.
These settings are documented in the appropriate place in the documentation, but for ease of identification, are repeated here:

- If you have a single AIO then control is directly to the AIO, so make sure [givtcp_rest](apps-yaml-inverter.md#rest-interface-inverter-control) lists the AIO's own GivTCP endpoint
- If you have multiple AIOs then all control of the AIOs is done through the Gateway; Predbat works this out from what GivTCP reports and configures them as one inverter
- If you configure the GivTCP entities in `apps.yaml` yourself (`givtcp_automatic: false`), see [geserial in apps.yaml](apps-yaml-inverter.md#geserial) for AIO, Gateway and 3-phase setups
- If you have a GivEnergy EMS, the simplest setup is to list the EMS's own GivTCP endpoint in **givtcp_rest**: Predbat then configures the plant through it
  and keeps the slots it does not use right by itself, see [GivEnergy EMS through GivTCP](apps-yaml-inverter.md#givenergy-ems-through-givtcp)
- If you have a GivEnergy EMS and configure its GivTCP entities in `apps.yaml` yourself (**inverter_type** `GEE`), set **idle_start_time** and **idle_end_time** to the EMS's discharge slot 1.
  The battery cannot discharge outside that slot, so Predbat keeps it at 00:00-23:59 while it is in control and not read only. Without these two settings, set the slot to 00:00-23:59 by hand.
  Leave each battery inverter's own charge slot 1 and discharge slot 1 at 00:00-23:59 too, and turn off the EMS's charge, export and discharge slots 2 and above by setting them to 00:00-00:00;
  Predbat does not check those through GivTCP entities you configure yourself
- If you have multiple AIOs you might want to consider setting [inverter charge and discharge limits](apps-yaml-inverter.md#inverter-control-configurations)
  unless you want to charge and discharge at the full 12kWh!
- Predbat scales the battery size by the state of health and depth of discharge GivTCP reports. If the size it shows is still wrong (2.6kWh, 5.2kWh and AIO batteries
  can be reported incorrectly to GivTCP) then set [battery_scaling in apps.yaml](apps-yaml-advanced.md#battery-size-scaling), which takes priority
- Predbat only uses the battery pause controls your inverter reports through GivTCP. If you configure the inverter yourself (`givtcp_automatic: false`) and have an older inverter
  (AC3 or Gen 1 hybrid) with firmware that has battery pause support you may need to [comment out pause start and end time controls in apps.yaml](apps-yaml-inverter.md#schedule)
- If you have a Gen 2, Gen 3 or AIO then you may need to set [inverter_reserve_max in apps.yaml](apps-yaml-advanced.md#inverter-reserve-maximum) to 98.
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
- If you have set **ge_cloud_automatic** to `true` and the GE Cloud does not return accurate **load_today** energy information, you can [override the GE Cloud load data](apps-yaml-inverter.md#givenergy-cloud-direct) by creating a custom template sensor and setting **ge_cloud_load_today_ignore** to true in `apps.yaml`.
- The charge/export slot start and end times are stored by GivEnergy in the timezone set on your GivEnergy account. Predbat reads this timezone from the GivEnergy account details and translates the slot times into
  the Predbat **timezone** setting, so the times shown on the Predbat select entities may differ from those shown in the GivEnergy portal if the two timezones do not match.

## GivEnergy with GE Cloud EMS

- First, [create a GivEnergy API key](apps-yaml.md#givenergy-cloud-data) so that Predbat can control your inverters
- Now copy the template `givenergy_ems.yaml` from templates over the top of your `apps.yaml` and edit
    - Set **ge_cloud_key** to your API key (ideally as `!secret ge_cloud_key`, see [Storing secrets](apps-yaml.md#storing-secrets))
    - The template already sets **ge_cloud_direct** and **ge_cloud_automatic** to `true`, so no inverter serial numbers are needed: Predbat finds the EMS and its inverters itself
- Predbat will auto-configure itself to use the appropriate GE Cloud controls for the EMS and if you add extra inverter and battery controls to `apps.yaml`, these will be ignored
- Predbat only uses slot 1, and the EMS would run any other slot that is set on its own schedule, so Predbat turns off the EMS's charge, export and discharge slots 2, 3 and 4 by setting their start and end times to 00:00.
  It does this while it is not read only: all three kinds in Control charge & discharge mode, and only the charge and discharge slots in Control charge mode, where export is left to you.
  Predbat logs the times each slot had, so note them if you may want them back. Check once in the GivEnergy portal that the slots are off, and set them to 00:00 by hand if they are not or if the log warns that one could not be turned off.
  Predbat re-reads these slots only every 7 days (every 10 minutes with **ge_cloud_poll_settings**), so if you set one again in the portal, turn it off there too
- On each battery inverter, leave its own charge slot 1 and DC discharge slot 1 set to 00:00-23:59 so that they never override a command from the EMS. Predbat re-reads these windows every 12 hours, with its other control settings; if it finds a slot 1 window set to anything else it warns in the log and in the Predbat status, and, while it is in control and not read only, puts the window back to 00:00-23:59. A change made in the GivEnergy portal can therefore stand for up to 12 hours before Predbat notices it.
- Predbat keeps the EMS's own discharge slot 1 at 00:00-23:59 too (re-reading it every 12 hours and putting it back if it has changed), and does not use it as an idle window. It controls the plant through the EMS:
    - the charge slot 1 window and its **Charge SOC % Limit 1** (the charge target),
    - the export slot 1 window and its **Export SOC % Limit 1** (the export target: the EMS exports down to it, then carries on as normal),
    - the discharge slot 1 **Discharge SOC % Limit 1** as the reserve (in eco the EMS does not discharge below it).
- On the battery inverters Predbat writes only the charge and discharge rates, to modulate power. It holds each one's eco off and its AC charge upper limit at 100% with the limit switched off, keeps any charge or discharge rate percentage, charge up to % and maximum output % at 100% so they cannot cap the rates it writes, and never writes their reserve or lower limits, slots 2-10, AC charge switch or real-time control.
- Predbat works out **load_today** for an EMS from its grid, solar and battery counters by energy balance, rather than from the EMS's own consumption counter, which counts battery charging from the grid as house load - see [EMS house load](components-inverters.md#ems-house-load-gecloud). If you would still rather use your own sensor, you can [override the GE Cloud load data](apps-yaml-inverter.md#givenergy-cloud-direct) by creating a custom template sensor and setting **ge_cloud_load_today_ignore** to `true` in `apps.yaml`.

## GivEnergy EMS with GE Local

[GE Local](https://github.com/dewet22/givenergy-hass) (`givenergy_local`) is a Home Assistant integration that talks to the GivEnergy EMS and its inverters directly over Modbus TCP on your network, with no GivTCP, MQTT broker or GivEnergy cloud involved.
Users running an EMS with two AC-coupled inverters have found it more reliable than GivTCP for local EMS control, and it provides the house load energy and power sensors that previously had to be built by hand with integral and utility meter helpers.

Predbat uses its built-in GivEnergy EMS inverter type (`GEE`) and controls the plant through the EMS charge and export slot 1, keeping the EMS discharge slot 1 open all day. The EMS reports battery power, PV, load and grid for the whole plant, while battery SoC, size, reserve and charge/discharge rate come from each inverter.
Thanks @njhcarroll for this configuration, and @andrewmusty and @markbw999 for the earlier GivTCP work on EMS local control.

- Install GE Local version 1.4.7 or later from the [Marketplace](install.md#hacs-and-the-marketplace) (or from HACS on Home Assistant 2026.10 or older), and configure it for your EMS
- Confirm that the EMS and both inverters show their sensors, and the EMS shows its charge, export and discharge slot controls
- Copy the template [givenergy_local_ems.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/givenergy_local_ems.yaml) over your `apps.yaml`. The template is for an EMS with two inverters; for a single inverter set `num_inverters: 1` and delete the second entry of every list
- At the top of `apps.yaml`, set:
    - **ems_serial**, **inv1_serial** and **inv2_serial** to your EMS and inverter serial numbers, in lower case as they appear in the GE Local entity names. It doesn't matter which inverter is 1 and which is 2
    - **area** to the Home Assistant area your GivEnergy devices are in, as Home Assistant includes the area at the start of the entity names (e.g. `sensor.garage_givenergy_ems_...` for the EMS and `sensor.garage_givenergy_inverter_...` for the inverters). If your devices have no area, remove `{area}_` from every entity name
- Check that every entity in `apps.yaml` exists in Developer Tools / States. GE Local can also write out a starting `apps.yaml` with the correct entity names for your install: in Home Assistant go to **Developer Tools → Actions** and run **GivEnergy Local: Generate Predbat Config**
- Set **inverter_limit** to each inverter's AC rating, e.g. 3000 for a 3 kW AC-coupled inverter
- Set **battery_rate_max** to each battery's maximum charge/discharge power in watts. Predbat plans with this figure and writes the charge and discharge rates as a percentage of it, so if it's missing or wrong, Predbat assumes 2600 W and the battery charges or exports faster or slower than planned
- Delete the `template: True` line and restart Predbat

The individual inverters must be set up so that they never override a command from the EMS:

- On each inverter set AC charge slot 1 and DC discharge slot 1 to 00:00-23:59
- On each inverter set the battery charge and discharge rates to their maximum (e.g. 3000 W), so that Predbat's charge and discharge rate percentages work as expected
- Predbat only uses slot 1 of each kind, and the EMS would run any other slot that is set on its own schedule, so turn EMS charge, export and discharge slots 2 and 3 off by setting their start and end times to 00:00

Notes:

- The EMS balances the inverters itself, so leave Predbat's inverter balancing off: **switch.predbat_balance_inverters_enable** is off by default, don't turn it on
- GE Local's house load (**load_today** / **load_power**) is worked out from the EMS power readings, so it only has data from the day you installed the integration. Wait a day or two before relying on Predbat's plan
- The template sets **idle_start_time** and **idle_end_time** to the EMS's discharge slot 1. The batteries cannot discharge outside that slot, so Predbat keeps it at 00:00-23:59 while it is in control and not read only, and does not use it as an idle window. GE Local's generated config leaves these two settings out; without them, set the slot to 00:00-23:59 by hand
- If a battery reports more capacity than it can use (e.g. an older battery with 80% depth of discharge), set its **battery_scaling** entry to 0.8
- GE Local's generated config leaves **reserve** and the charge and discharge rates out (it notes that the EMS controller has no register for them). The template sets them on each inverter instead, which is how this setup has been tested
- GE Local's generated config also leaves out **discharge_target_soc**. The template points it at the EMS export slot 1 target SoC, so Predbat keeps that target at the reserve and the EMS can't export the batteries below it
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

**It cannot control export.** The AlphaESS Open API has no forced-export, working-mode or dispatch endpoint, and its discharge window turns out to be a *permission* window rather than a forced export, so neither Force Export nor Freeze Export reaches the grid - see [AlphaESS cannot be used to control export](apps-yaml-inverter.md#alphaess-cannot-be-used-to-control-export) for the detail and for why you should set `select.predbat_mode` to `Control charge` on these systems. Forced export is available on the hardware over local Modbus, just not over the cloud API.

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

See [AlphaESS Cloud API](apps-yaml-inverter.md#alphaess-cloud-api) in `apps.yaml` for the full list of `alphaess_*` settings, defaults and important behaviour to be aware of - including the export-control limitation above, and the write-timing, freeze-signalling, `export_limit` and `battery_rate_max` notes that apply to every AlphaESS install.

## Anker SOLIX X1

The Anker SOLIX X1 hybrid inverter has no native Predbat integration. It is read and controlled locally over Modbus TCP by the [anker-x1-ha](https://github.com/afewyards/anker-x1-ha) integration, and Predbat drives it through its generic [Service API](inverter-custom.md#service-api).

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

See the components documentation for details [Components - DEYE Cloud API](components-inverters.md#deye-cloud-api-deye)

## Enphase Cloud

**Experimental**

Predbat has a built-in Enphase Cloud integration that logs in to the Enphase Enlighten cloud (the same unofficial web endpoints used by the Enlighten app/web site) for monitoring and battery control of Enphase IQ Battery systems - no local Home Assistant integration is required.

**Important**: there is no official Enphase API with battery control, so this relies on the unofficial Enlighten web-app API which Enphase may change without notice. Accounts with multi-factor authentication (MFA) enabled are **not supported** - disable MFA on the Enphase account before use.

- Copy the [enphase_cloud.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/enphase_cloud.yaml) template over the top of the supplied `apps.yaml` and set `enphase_username` and `enphase_password` to your Enlighten account credentials.
- Set `enphase_automatic: True` to have Predbat wire up all the sensor and control entities automatically - no manual `apps.yaml` sensor configuration is required.
- Predbat controls the battery by writing Enphase schedules: charge windows become charge-from-grid (CFG) schedules, export windows become discharge-to-grid (DTG) schedules, and freeze-export windows use restrict-battery-discharge (RBD) schedules, with the reserve set through the battery profile. `automatic_config` requires the site to support both CFG and DTG and fails configuration otherwise. Writes are cached optimistically and corrected by the next periodic re-read if they didn't land.
- When the plan holds the battery (Freeze charging, Hold charging, Hold for car, Hold for iBoost) Predbat sets the reserve to the battery's current charge level rounded down, not 1% above it, so the battery is never asked to charge up to a reserve above its charge level - see [How Predbat holds a Powerwall](inverter-tesla.md#how-predbat-holds-a-powerwall), which works the same way.

See the components documentation for details [Components - Enphase API](components-inverters.md#enphase-api-enphase)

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

See the components documentation for details [Components - Fox cloud](components-inverters.md#fox-ess-api-fox)

## Fronius GEN24

<a id="prerequisites"></a>
<a id="step-1-create-ha-helpers"></a>
<a id="step-2-create-a-template-sensor-for-battery-soc-in-kwh"></a>
<a id="step-3-configure-shell_command-and-create-utility-meters"></a>
<a id="step-4-create-bridge-automations"></a>
<a id="step-5-configure-appsyaml"></a>
<a id="fronius-notes"></a>

These sections have moved to their own page, [Fronius GEN24](inverter-fronius.md):

- [Fronius GEN24](inverter-fronius.md#fronius-gen24)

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
  If the maximum is lower than **battery_rate_max**, Home Assistant rejects Predbat's writes above it, and the log shows `Warn: Inverter 0 write to charge_rate failed` (or `discharge_rate`) every cycle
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

Turn **switch.predbat_inverter_set_charge_before** off (it is only shown in [expert mode](customisation.md#expert-mode)).
Predbat starts a charge by calling `charge_start_service`, which puts the inverter's work mode into `Battery first`, and with this switch on it does that up to 30 minutes before the charge is due.
The inverter then starts charging the battery from the grid straight away, before the cheaper rate begins. With the switch off, Predbat changes the work mode when the charge starts ([#6780](https://github.com/springfall2008/batpred/pull/6780)).

## Hanchu ESS Cloud

**Experimental**

Predbat has a built-in Hanchu ESS Cloud integration that talks to the Hanchu cloud directly, using the e-mail address and password you sign into the Hanchu phone app with. It needs no Home Assistant integration and no bridge script. It replaces the older setup that drove Predbat through the [hanchu-ess-ha](https://github.com/upton68/hanchu-ess-ha) integration and a bridge script; if you still run that, its guide is now kept in [that integration's own docs](https://github.com/upton68/hanchu-ess-ha/blob/main/docs/predbat-bridge.md). Use one or the other, not both.

Hanchu publish no API specification, so this integration was built by reading open-source Home Assistant integrations and has so far been tested on only a couple of units. Please report what you see. Every request and response is traced to the log by default, which is what an issue report needs; once everything works you can set `hanchu_api_debug: False` to quieten the log, and turn it back on before reporting a problem.

Copy the template [hanchu.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/hanchu.yaml) over your `apps.yaml` and set `hanchu_account` and `hanchu_password` (keep them in `secrets.yaml` - see [Storing secrets](apps-yaml.md#storing-secrets)). With `hanchu_automatic: True` Predbat finds your inverter and wires up its sensors and controls for you. Set `hanchu_control_enable: False` to monitor only.

With `hanchu_automatic: True` Predbat's discovery also sets **switch.predbat_inverter_hybrid** from the inverter's AC-coupled setting: off when it reports AC coupling, on otherwise, and left alone when the unit does not report it (see [The hybrid setting](discovery-catalogue.md#the-hybrid-setting)). A value you set by hand is put back on the next changed report (including after every restart); set [`inverter_hybrid_override`](apps-yaml-inverter.md#inverter_hybrid_override) to manage the switch yourself.

With `hanchu_automatic: True` Hanchu hands its inverter configuration to Predbat's discovery rather than writing it itself (see [Automatic configuration](discovery-catalogue.md#automatic-configuration)), once the first telemetry poll has succeeded:

- Each inverter takes an inverter slot after any you configured by hand, and an inverter found later is configured without a restart. A slot you configured by hand as `HanchuCloud` with entities that name no inverter serial is kept, and Hanchu warns about it: if it is the same inverter, remove it from `apps.yaml`, or it is counted and driven twice. A slot whose entities name the serial, such as the old automatic configuration saved into `apps.yaml`, is taken over by discovery.
- A rating (battery size, charge rate, inverter limit) is used for each inverter that has a figure for it, even if another inverter does not. An inverter without one keeps your `apps.yaml` value. With more than one inverter of any kind, give a list with one entry per inverter (a single value applies to the first inverter only).
- `load_today`, `import_today`, `export_today` and `pv_today` are configured only once every inverter has reported them, as Predbat adds the inverters' totals together. Until then that total is not configured from discovery. A total you name yourself is always kept, as described below. If an inverter found later never reports one that is already configured, the total covers only the others until Predbat restarts.
- Each inverter's `inverter_reserve_max` is the highest reserve it accepts (45% on the units seen so far), or your `apps.yaml` value where that is lower. A higher value of yours is lowered for the Hanchu only; other inverters keep it (see [A limit a record names](discovery-catalogue.md#a-limit-a-record-names)).

If you name `load_today`, `import_today`, `export_today` or `pv_today` in `apps.yaml` yourself, your entry is kept as the total for the whole site: no Hanchu inverter's counter is added to it, so it must cover all of them. This includes a total you wrote for an inverter you configured by hand: add each Hanchu inverter's own sensor (`sensor.predbat_hanchu_<serial>_load_today`, and likewise for the other totals) to that list. The ones you leave out are still configured automatically. Any sensor you set must be a cumulative kWh total for the day that Home Assistant records history for.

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

The API does not report a grid export limit, so if your connection is capped below the inverter rating (G98/G99) set `export_limit` yourself. With more than one inverter, give `export_limit` as a list with one entry per inverter adding up to your site's limit (see [export_limit](apps-yaml-inverter.md#export_limit)).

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

The custom house_load_today sensor is required. You can't use grid import instead, because solar generation that the house uses directly never passes through the meter, so the load would be understated.

Second, create three input_number helpers, indevolt_charge_rate and indevolt_discharge_rate with a range of 0 to your battery max values in W, and indevolt_charge_limit from 0 to 100 %.
These helpers are write targets only, the real values go as parameters to service calls but Predbat needs writeable entities.  Set the charge and discharge rate helpers initially to the battery's max power (e.g. 1200W).

Third, copy the supplied Indevolt `apps.yaml` over the top of the supplied one and edit for your system.  There are a number of placeholder entries that will need configuring for your system.

Fourth, you will need to set inverter and battery loss figures appropriately as the Indevolt round trip efficiency is below Predbat's default values.  Suggest setting input_number.predbat_battery_loss and input_number.predbat_battery_loss_discharge to 0.08 each, and input_number.predbat_inverter_loss to 0.04.<BR>
When Predbat has been running for a while suggest measuring your own values from the daily charge and discharge counters.

Fifth, turn the 'allow grid charging' switch to 'on' on the Indevolt battery, otherwise the battery won't charge from the grid and there'll be no indication as to why this is happening!

## Indra V2H / V2G

The Indra V2H is a bi-directional EV charger: the car plugged into it is the home battery. Predbat drives it through the [ha-indrav2h](https://github.com/creatingwake/ha-indrav2h) integration by changing one control, `select.indra_v2h_operating_mode`.
No helpers, scripts or automations are needed.

- Install the ha-indrav2h integration (copy `custom_components/indrav2h` into your Home Assistant config folder and restart) and log in with your Indra account.
 Check that `select.indra_v2h_operating_mode` and the `sensor.indra_v2h_*` entities appear.
- Copy the template [indra_v2h.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/indra_v2h.yaml) over your `apps.yaml`.
- The Indra has no daily energy totals or solar data, so set **import_today**, **export_today**, **pv_today** and **pv_power** to your own energy meter and solar inverter sensors.
- Set **load_today** to the house's own consumption, leaving out the car's charging and discharging. Don't use your smart meter's consumption or import sensor: it counts the car's charging as house load, so Predbat would forecast yesterday's car charge as load again on top of the charge it plans.
 Build it as solar + car discharge - car charge + import - export, as in [Data from Home Assistant](apps-yaml.md#data-from-home-assistant), with the car's charge and discharge energy integrated from `sensor.indra_v2h_power_to_ev` (positive is charging).
- Set **soc_max** to the usable size of the car battery in kWh (allow for battery degradation on older cars).
- Set **inverter_limit**, **inverter_limit_charge**, **inverter_limit_discharge** and **battery_rate_max** to your Indra's rating in watts.
- Set **battery_min_soc** to the lowest car SoC % you want Predbat to plan to discharge to.
 Predbat can't enforce it: the Indra has no reserve or discharge rate control, so in Demand (`LOAD_MATCH`) the car keeps covering the house load down to the Indra's or the car's own limit. Set the minimum charge level in the Indra app or the car to protect your driving range.
- Delete the `template: True` line and restart Predbat.

Predbat maps each of its actions to one Indra operating mode:

| Predbat action | Indra mode | What happens |
| -------------- | ---------- | ------------ |
| Charge | `CHARGE` | The car charges from the grid at full rate |
| Freeze charge / hold | `EXPORT_MATCH` | Intended to stop the car discharging while surplus solar still goes into the car (still being verified on real hardware, see below) |
| Demand (normal running) | `LOAD_MATCH` | The car discharges to cover the house load |
| Force export | `DISCHARGE` | The car discharges at full rate and exports to the grid |

### Indra notes

- The Indra has no target SoC, reserve or charge rate controls. Predbat starts and stops charging itself, and holds the car at its target SoC with the freeze charge service.
- `EXPORT_MATCH` as the hold mode is still being verified on real hardware. If you see the car discharge during a hold, change the `charge_freeze_service` option in your `apps.yaml` to `IDLE` and [report it](https://github.com/springfall2008/batpred/issues).
- `sensor.indra_v2h_house_load` is the Indra's grid CT reading (positive for import, negative for export), so it is used as **grid_power** with **grid_power_invert** set.
 `sensor.indra_v2h_power_to_ev` is positive when charging the car, so **battery_power_invert** is set.
- When the car is unplugged the Indra sensors go `unavailable` and Predbat will log warnings. If you drive the car during the day, consider an automation that turns on `switch.predbat_set_read_only` while the car is unplugged and off again a minute after it is plugged back in, so Predbat does not plan on a stale SoC.
- The integration uses the Indra cloud API, so a mode change can take a minute or so to show on the charger.
- If you have a second EV on a separate charger, configure it in the car charging section as normal. Do not add the car on the Indra there; it is already the home battery.

## Kostal Plenticore


These sections have moved to their own page, [Kostal Plenticore](inverter-kostal.md):

- [Kostal Plenticore](inverter-kostal.md#kostal-plenticore)

## LuxPower

<a id="freeze-charging"></a>
<a id="freeze-exporting"></a>
<a id="home-assistant-restart-recovery"></a>
<a id="notes"></a>
<a id="troubleshooting"></a>

These sections have moved to their own page, [LuxPower](inverter-luxpower.md):

- [LuxPower](inverter-luxpower.md#luxpower)

## Predbat Gateway

The Predbat Gateway (also called the Predbat Hub) is a small device that connects to your inverter locally and talks to Predbat over MQTT, so Predbat can read and control the inverter without a Home Assistant integration in between. Predbat uses inverter type `GWMQTT` for it.

The Gateway is for Predbat.com users: when you pair a Gateway there, its device ID and the MQTT connection settings are supplied for you.

Once paired, Predbat configures the inverters the Gateway reports for you. Per-inverter and site settings you give in `apps.yaml` are kept, except `inverter_type` and `num_inverters`, and Predbat also clears `givtcp_rest` and turns off `ge_cloud_data` and `ge_cloud_direct`. With `gateway_display_only` on, Predbat configures nothing, and all these settings stay as you set them.
See [Predbat Gateway (gateway)](components-inverters.md#predbat-gateway-gateway) for the options and what they do.

## Sigenergy

<a id="sigenergy-sigenstor"></a>
<a id="sigenergy-cloud"></a>
<a id="obtaining-sigenergy-cloud-api-credentials"></a>
<a id="storing-credentials-in-secretsyaml"></a>
<a id="configuring-appsyaml"></a>
<a id="first-run-onboarding-approval"></a>
<a id="temporarily-returning-control-to-the-sigenergy-app"></a>
<a id="offboarding-leaving-predbat-vpp-entirely"></a>

These sections have moved to their own page, [Sigenergy](inverter-sigenergy.md):

- [SigEnergy Sigenstor](inverter-sigenergy.md#sigenergy-sigenstor)
- [Sigenergy Cloud](inverter-sigenergy.md#sigenergy-cloud)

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

## SolaX

<a id="solax-cloud"></a>
<a id="solax-gen4-inverters"></a>
<a id="solax-gen2-inverters"></a>

These sections have moved to their own page, [SolaX](inverter-solax.md):

- [Solax Cloud](inverter-solax.md#solax-cloud)
- [Solax Gen4+ Inverters](inverter-solax.md#solax-gen4-inverters)
- [Solax Gen2 Inverters](inverter-solax.md#solax-gen2-inverters)

## Solis Cloud

**Experimental**

- Predbat now has a built-in Solis cloud integration.

See the components documentation for details [Components - Solis cloud](components-inverters.md#solis-cloud-api-solis)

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

The integration's **RC Force Charge/Discharge** select has no hold option, and with it on `None` the inverter runs in self-use and ignores the RC force powers.
So Predbat holds the battery (Hold for car, Hold for iBoost, and holding at a charge target) by selecting `Solis RC Force Battery Discharge` with the RC force discharge power at 0W.
This has been confirmed to hold the battery during car charging on a Solis RAI-3K-48ES-5G ([#6772](https://github.com/springfall2008/batpred/issues/6772)).
It is expected to stop the battery charging from solar for the length of the hold, the same trade-off as on Sigenergy; that part has not yet been checked on Solis hardware.

If your `apps.yaml` came from an earlier copy of the template, add its `charge_freeze_service` and set `charge_discharge_with_rate: true` in the `inverter:` block.
Without them, the battery keeps discharging while Predbat reports a hold.
Always add both together: `charge_discharge_with_rate: true` is what sets the discharge power to 0W when SoC is just above a charge target (within 1%).
With only `charge_freeze_service`, the inverter is put into force discharge at full power in that band and exports, which is worse than adding neither.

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

Sungrow SH hybrid inverters (SH5.0RT, SH10RT, SH6.0RS, etc.) are read and controlled locally over Modbus by mkaiser's [Sungrow SHx Modbus integration](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant). Predbat has no built-in Sungrow inverter type, so it uses a custom inverter definition and controls the inverter through Home Assistant services.

When Predbat charges or exports, it sets the forced charge/discharge power, puts the inverter's **EMS mode** into `forced`, and sets **Battery forced charge discharge** to `charge` or `discharge`. When it stops, it sets the command back to `stop` and the EMS mode back to `self_consumption`.
The order matters: the EMS mode has to be `forced` before the forced command is sent, and the command has to be stopped before leaving forced mode.
Thanks @shelldor, @A-ssson and @fllash333 for this configuration.

**Which version of mkaiser's package this covers:** the template is for mkaiser's Home Assistant integration (v1.0.0 and later), and has been tested with v1.0.9.
Before v1.0.0 mkaiser's project was a YAML Modbus package (last release [yaml-package-2026-12-21](https://github.com/mkaiser/Sungrow-SHx-Inverter-Modbus-Home-Assistant/tree/yaml-package-2026-12-21)), whose **EMS mode** and **Battery forced charge discharge** options have different names. If you are still on the YAML package, change them in the template's services:

| Integration (as in the template) | YAML package |
| --- | --- |
| `self_consumption` | `Self-consumption mode (default)` |
| `forced` | `Forced mode` |
| `stop` | `Stop (default)` |
| `charge` | `Forced charge` |
| `discharge` | `Forced discharge` |

- Install mkaiser's integration as described in its README and confirm that its sensors are working, and that you can change the **EMS mode**, **Battery forced charge discharge**, **Battery forced charge discharge power** and **Battery max charge/discharge power** controls from Home Assistant
- Check the entity IDs. The integration's IDs include the device name even if you choose to keep the old IDs during setup, so either rename its entities in Home Assistant to the IDs the template uses (`select.ems_mode`, `select.battery_forced_charge_discharge`, `number.battery_forced_charge_discharge_power`, `number.battery_max_charge_power`, `number.battery_max_discharge_power` and the sensors), or change the template to match
- Copy the template [sungrow_sh.yaml](https://raw.githubusercontent.com/springfall2008/batpred/main/templates/sungrow_sh.yaml) over your `apps.yaml`
- Set **soc_max** to the *usable* size of your battery in kWh. The integration's `sensor.battery_level` runs from 0 to 100% across the range between the inverter's minimum and maximum SoC settings, so usable size = capacity × (max SoC - min SoC) / 100
- Set **battery_rate_max** to your battery's maximum charge/discharge power and **inverter_limit** to the AC rating of your inverter (e.g. 10000 for an SH10RT).
  The integration caps the battery power controls by battery model (e.g. 8100 W for an SBR160), and rejects writes above that cap, so raise the battery max power in the integration's options if your battery can take more, or keep **battery_rate_max** within the cap
- Delete the `template: True` line and restart Predbat

Notes:

- The charge and discharge slot times are not used. You don't need `charge_start_time`, `charge_end_time`, `discharge_start_time` or `discharge_end_time` entries or helpers, as the inverter definition sets **has_charge_enable_time** and **has_discharge_enable_time** to False and Predbat creates its own placeholders
- You don't need an `inverter_mode` entry or helper either. Sungrow has no GivEnergy-style mode select, so Predbat keeps its own placeholder for it
- `idle_start_service` is not a Predbat setting and is ignored if you add it
- Older versions of mkaiser's package used `input_select.set_sg_ems_mode`, `input_select.set_sg_battery_forced_charge_discharge_cmd` and `input_number.set_sg_*` helpers rather than the `select.` and `number.` entities, and their **Daily consumed energy** left out grid import, which skews Predbat's overnight load prediction.
  Update to the current version, or if you can't, use the helper names in the services and create a house load sensor as described in [Data from Home Assistant](apps-yaml.md#data-from-home-assistant)
- **Thermal management:** Sungrow inverters can get hot at full charge or export power. If yours does, lower **battery_rate_max** to a power it can sustain, as that is the figure Predbat plans with.
  An automation that lowers `number.battery_forced_charge_discharge_power` (or the battery max charge/discharge power) when `sensor.inverter_temperature` is high doesn't work as a substitute: Predbat writes those controls itself each time it starts a charge or export, so it overwrites the lower value and doesn't plan around it
- **Master/slave pairs** (e.g. two SH10RT with solar on the master only): users have run these as one Predbat inverter, with `soc_max`, `battery_rate_max` and `inverter_limit` set to the totals for both, and each service calling the EMS mode and forced command controls of both inverters (master first).
  Predbat's `{power}` is then the total for the pair, so if each service writes it to both inverters' forced charge/discharge power, the pair runs at twice the planned power. A tested way round this for two inverters is still wanted
- **Modbus proxies:** one user found that, through a Modbus proxy, some back-to-back writes were lost without an error, leaving an inverter in forced discharge. A direct Modbus connection didn't show this
- Freeze charge and freeze export are turned off in the inverter definition. Some users approximate them with `charge_freeze_service` and `discharge_freeze_service` services that set the battery max discharge (or charge) power to its minimum, but as Predbat also writes those controls as its **charge_rate** and **discharge_rate**, test this carefully on your own system first

## Sunsynk inverters

<a id="sunsynk-cloud"></a>
<a id="sunsynk-connect-account-and-region"></a>
<a id="sunsynk-cloud-on-predbatcom-saas"></a>
<a id="verifying-with-the-sunsynk-diagnostics-cli"></a>
<a id="sunsynk-cloud-automatic-configuration"></a>
<a id="sunsynk-cloud-inverter-control"></a>
<a id="sunsynk"></a>

These sections have moved to their own page, [Sunsynk inverters](inverter-sunsynk.md):

- [Sunsynk Cloud](inverter-sunsynk.md#sunsynk-cloud)
- [Sunsynk](inverter-sunsynk.md#sunsynk)

## Tesla Powerwall

<a id="teslemetry-component-beta"></a>
<a id="teslemetry-local-control"></a>
<a id="how-predbat-reads-a-powerwalls-battery-level"></a>
<a id="how-predbat-holds-a-powerwall"></a>
<a id="manual-configuration-via-home-assistant-integrations"></a>
<a id="option-1-tesla-fleet-integration"></a>
<a id="option-2-another-integration"></a>
<a id="automations"></a>

These sections have moved to their own page, [Tesla Powerwall](inverter-tesla.md):

- [Tesla Powerwall](inverter-tesla.md#tesla-powerwall)

## Victron

<a id="victron-before-you-start-all-routes"></a>
<a id="victron-route-a-target-soc"></a>
<a id="victron-route-a-appsyaml"></a>
<a id="victron-route-a-is-predbat-running"></a>
<a id="victron-route-a-target-soc-to-ess-minimum-soc"></a>
<a id="victron-route-a-freeze-export-through-the-charge-current"></a>
<a id="victron-route-a-predbat-settings"></a>
<a id="victron-route-a-known-limitations"></a>
<a id="victron-route-b-grid-setpoint-and-ess-limits"></a>
<a id="victron-route-c-follow-predbatstatus"></a>

These sections have moved to their own page, [Victron](inverter-victron.md):

- [Victron](inverter-victron.md#victron)

## Custom inverter definitions

<a id="i-want-to-add-an-unsupported-inverter-to-predbat"></a>
<a id="inverter-control-options"></a>
<a id="has_mqtt_api"></a>
<a id="service-api"></a>
<a id="charge_start_service"></a>
<a id="charge_freeze_service"></a>
<a id="charge_stop_service"></a>
<a id="discharge_start_service"></a>
<a id="discharge_freeze_service"></a>
<a id="discharge_stop_service"></a>
<a id="output_charge_control"></a>
<a id="charge_control_immediate"></a>
<a id="current_dp"></a>
<a id="charge_discharge_with_rate"></a>
<a id="has_charge_enable_time"></a>
<a id="has_discharge_enable_time"></a>
<a id="has_target_soc"></a>
<a id="target_soc_used_for_discharge"></a>
<a id="has_reserve_soc"></a>
<a id="has_timed_pause"></a>
<a id="time_button_press"></a>
<a id="support_charge_freeze"></a>
<a id="support_discharge_freeze"></a>
<a id="support_feedin_first"></a>
<a id="has_ge_inverter_mode"></a>
<a id="has_ge_eco_toggle"></a>
<a id="has_idle_time"></a>
<a id="has_time_window"></a>
<a id="charge_time_format"></a>
<a id="charge_time_entity_is_option"></a>
<a id="can_span_midnight"></a>
<a id="clock_time_format"></a>
<a id="num_load_entities"></a>
<a id="soc_units"></a>
<a id="write_and_poll_sleep"></a>
<a id="rate_step_percent_of_capacity"></a>
<a id="reserve_above_soc_charges_from_grid"></a>
<a id="reserve_full_only_above_80"></a>
<a id="reserve_via_discharge_rate"></a>
<a id="min_export_minutes"></a>

These sections have moved to their own page, [Custom inverter definitions](inverter-custom.md):

- [I want to add an unsupported inverter to Predbat](inverter-custom.md#i-want-to-add-an-unsupported-inverter-to-predbat)
- [Inverter control options](inverter-custom.md#inverter-control-options)
