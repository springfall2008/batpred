# Start here

Predbat plans when your home battery should charge from the grid, hold its charge or export, using your energy prices,
a solar forecast and your past usage. It runs inside [Home Assistant](glossary.md#home-assistant).
If you would rather not run Home Assistant yourself, [PredBat Cloud](https://predbat.com/) is a paid, hosted version.

If you are new to Predbat, read these pages in this order:

1. [What does Predbat do?](what-does-predbat-do.md): what it plans, and the words it uses for batteries and tariffs.
2. [Words of caution](caution.md): what to check before you let Predbat control your inverter.
3. [Install summary](installation-summary.md): the checklist of install steps. Each step links to the detail in [Install details](install.md).
4. [Inverter setup](inverter-setup.md): the settings and `apps.yaml` template for your inverter.
5. [Energy rates](energy-rates.md): telling Predbat your import and export prices.
6. [Configuration guide](configuration-guide.md): recommended settings for common tariffs, to get a sensible first plan.
7. [Web interface](web-interface.md): reading the plan Predbat has made.

Predbat starts in **Monitor** mode: it predicts your battery level from your inverter's current settings,
but plans no charging or exporting of its own and changes nothing. When you are happy with your setup, choose a
[mode](customisation.md#predbat-mode) that lets it take control, then check what it does over the first few days.

If you meet an unfamiliar word, see the [Glossary](glossary.md). If something is not working, see the [FAQ](faq.md),
then ask in the [Predbat Facebook group](https://www.facebook.com/groups/1477599886299106) or
[raise a GitHub issue](https://github.com/springfall2008/batpred/issues).
