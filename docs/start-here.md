# Start here

Predbat plans when your home battery should charge from the grid, hold its charge or export, using your energy prices,
a solar forecast and your past usage. It usually runs as an app in [Home Assistant](glossary.md#home-assistant);
it can also run in Docker.
If you would rather not run Home Assistant yourself, [PredBat Cloud](https://predbat.com/) is a paid, hosted version.

If you are new to Predbat, read these pages in this order:

1. [What does Predbat do?](what-does-predbat-do.md): what it plans, and the words it uses for batteries and tariffs.
2. [Words of caution](caution.md): what to check before you let Predbat control your inverter.
3. [Install summary](installation-summary.md): the checklist of install steps. Each step links to the page with the detail, starting with [Install details](install.md).
4. [Inverter setup](inverter-setup.md): the settings and `apps.yaml` template for your inverter.
5. [Energy rates](energy-rates.md): telling Predbat your import and export prices.
6. [Configuration guide](configuration-guide.md): recommended settings for common tariffs, to get a sensible first plan.
7. [Web interface](web-interface.md): reading the plan Predbat has made.

Predbat makes no plan until you delete the `template: True` line from `apps.yaml`; until then **predbat.status** shows
'Error: Template Configuration'. A new install starts in **Monitor** mode: Predbat predicts your battery level from your
inverter's current settings, but plans no charging or exporting of its own. To watch its plan before it takes control of
your inverter, choose a [mode](customisation.md#predbat-mode) and turn on **switch.predbat_set_read_only**, as
[Install details](install.md#ready-to-light-the-touch-paper) describes. When you are happy with the plan, turn read-only off
and check what Predbat does over the first few days.

If you meet an unfamiliar word, see the [Glossary](glossary.md). If something is not working, see the [FAQ](faq.md),
then ask in the [Predbat Facebook group](https://www.facebook.com/groups/1477599886299106) or
[raise a GitHub issue](https://github.com/springfall2008/batpred/issues).
