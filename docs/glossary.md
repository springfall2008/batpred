# Glossary

Words you will meet in these docs. Battery, solar and plan terms such as SoC, charge limit, slot, PV10 and hybrid
inverter are explained in [What does Predbat do?](what-does-predbat-do.md#terminology).

## Home Assistant

- **Home Assistant** - The home automation software Predbat usually runs in. It collects readings from your devices and
  lets programs such as Predbat control them.
- **App** - A program that Home Assistant installs and runs alongside itself, from **Settings** → **Apps**.
  Predbat, GivTCP and the file editors are apps. They used to be called add-ons.
- **Integration** - Home Assistant's connection to a device or online service, such as the Octopus Energy or Solcast
  integration. An integration creates entities.
- **Entity** - One reading or control in Home Assistant, named by its type and a name, such as
  `switch.predbat_expert_mode` or `select.predbat_mode`. Predbat reads your inverter's entities and creates its own;
  most of its readings are named `predbat.` and a name, such as `predbat.status`.
- **Marketplace / HACS** - Where community integrations and cards come from: the Marketplace on Home Assistant 2026.11
  and newer, HACS on older versions. See [HACS and the Marketplace](install.md#hacs-and-the-marketplace).
- **YAML** - The text format of Home Assistant's and Predbat's configuration files. Indentation (the spaces at the
  start of a line) is part of the meaning, so keep it exactly as in the examples.

## Predbat set-up

- **`apps.yaml`** - Predbat's main configuration file: which inverter you have, which entities to read and your
  tariffs. See [apps.yaml settings](apps-yaml.md).
- **Template** - A ready-made `apps.yaml` for one type of inverter, which you copy and adjust. It starts with a
  `template: True` line, which you delete once your settings are right; Predbat makes no plan until you do.
  See [Inverter setup](inverter-setup.md).
- **`secrets.yaml`** - A separate file for passwords and API keys, so they need not be written in `apps.yaml`.
  See [Using secrets.yaml](apps-yaml.md#using-secretsyaml).
- **Component** - A part of Predbat that you can turn on or off. Many connect Predbat directly to a device or online
  service, without a separate Home Assistant integration. See [Components](components.md).
- **GivTCP** - The app that connects Home Assistant to a GivEnergy inverter on your home network.
- **Solar forecast** - A prediction of your solar generation from Solcast, Open-Meteo or Forecast.solar.
  See [Solar Forecast Install](install.md#solar-forecast-install).

## Controlling Predbat

- **Plan** - Predbat's schedule of when to charge, hold or export over the coming hours, recalculated every few
  minutes. See [Web interface](web-interface.md) and the [Predbat Plan card](predbat-plan-card.md).
- **Mode** - How much Predbat controls, chosen with **select.predbat_mode**. **Monitor** only predicts from your
  inverter's current settings; each other mode lets Predbat control more. See [Predbat mode](customisation.md#predbat-mode)
  for what each one does.
- **Read-only** - **switch.predbat_set_read_only**: Predbat keeps planning but stops controlling your inverter.
  Turning it on (or off) first resets the inverter to its default settings, so settings you made by hand are overwritten.
- **Expert mode** - **switch.predbat_expert_mode**: shows Predbat's advanced settings. Off by default for new installs.
  See [Expert mode](customisation.md#expert-mode).

## Energy and tariffs

- **kW and kWh** - kW (kilowatts) is power: how fast energy flows at a moment. kWh (kilowatt hours) is energy: an
  amount used or stored. A 3 kW charger running for 2 hours delivers 6 kWh.
- **Agile** - An Octopus Energy tariff whose price changes every half hour.
- **Intelligent Octopus Go** - An Octopus Energy tariff that gives you extra low-price periods, called dispatches,
  when it charges your car. See [Energy rates](energy-rates.md).
- **VPP** - A virtual power plant: a service that pays you to export from your battery when the grid is under strain,
  such as [Axle VPP](energy-rates.md#axle-vpp).
- **CT clamp** - A sensor clipped round a mains cable that measures how much power flows through it. Your inverter
  uses one to see how much you import or export.
- **MPAN** - The number that identifies your electricity supply point in the UK, shown on your bill.
