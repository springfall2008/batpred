# Introduction

New to Predbat? See [Start here](start-here.md).

Home battery prediction and automatic charging for Home Assistant supporting multiple inverters including (see [Inverter setup](inverter-setup.md) for the full list):

- [AlphaESS (Cloud)](inverter-setup.md#alphaess-cloud)
- [Anker SOLIX X1](inverter-setup.md#anker-solix-x1)
- [Canadian Solar EP Cube (Cloud)](inverter-setup.md#canadian-solar-ep-cube)
- [Deye (Cloud)](inverter-setup.md#deye-cloud)
- [Enphase (Cloud)](inverter-setup.md#enphase-cloud)
- [Fox (Local & Cloud)](inverter-setup.md#fox)
- [Fronius GEN24](inverter-fronius.md#fronius-gen24)
- [GivEnergy Hybrid, AC, AIO and EMS (Local & Cloud)](inverter-setup.md#givenergy-with-givtcp)
- [Growatt (Cloud & Solar Assistant)](inverter-setup.md#growatt-cloud-openapi)
- [Hanchu ESS (Cloud)](inverter-setup.md#hanchu-ess-cloud)
- [Huawei](inverter-setup.md#huawei)
- [Kostal Plenticore](inverter-kostal.md#kostal-plenticore)
- [LuxPower](inverter-luxpower.md#luxpower)
- [Sigenergy Sigenstor (Local & Cloud)](inverter-sigenergy.md#sigenergy-sigenstor)
- [Sofar](inverter-setup.md#sofar-inverters)
- [Solar Assistant](inverter-setup.md#growatt-with-solar-assistant)
- [SolarEdge](inverter-setup.md#solaredge-inverters)
- [Solax (Local & Cloud)](inverter-solax.md#solax-gen4-inverters)
- [Solis (Local & Cloud)](inverter-setup.md#solis-cloud)
- [Sunsynk (Local & Cloud)](inverter-sunsynk.md#sunsynk)
- [Tesla Powerwall](inverter-tesla.md#tesla-powerwall)
- [Victron (using Home Assistant automations)](inverter-victron.md#victron)

Also known by some as Batpred or Batman!

![icon](https://github.com/springfall2008/batpred/assets/48591903/7c207423-1423-4f88-beb2-d1da5cfbfeeb) ![image](https://github.com/springfall2008/batpred/assets/48591903/e98a0720-d2cf-4b71-94ab-97fe09b3cee1)

## License

Please see [License](https://github.com/springfall2008/batpred/blob/main/License.md)

```text
Copyright (c) Trefor Southwell 2025-2026 - All rights reserved
This software may be used at no cost for personal use only
No warranty is given, either expressed or implied
```

For support please raise a GitHub ticket or use the Facebook Group: [Predbat](https://www.facebook.com/groups/1477599886299106) and
watch my [YouTube Channel](https://www.youtube.com/@springfall2008)

- Use my referral code for Octopus Energy: <https://share.octopus.energy/jolly-eel-176>
- Use my referral code for Axle Energy (UK): <https://vpp.axle.energy/landing/grid?ref=R-VWIICRSA>

Some inverters have their own groups e.g.:

- [GivTCP](https://www.facebook.com/groups/615579009972782)
- [Solis](https://www.facebook.com/groups/288045168816481)

If you want to buy me a beer then please use [Paypal](https://paypal.me/predbat?country.x=GB&locale.x=en_GB) or [GitHub sponsor](https://github.com/springfall2008)
![image](https://github.com/springfall2008/batpred/assets/48591903/b3a533ef-0862-4e0b-b272-30e254f58467)

If you are finding Home Assistant and Predbat too difficult to set up yourself there is now [PredBat Cloud](https://predbat.com/) which is a paid for version of Predbat hosted in the cloud.
Please note that while I have given permission for PredBat Cloud to operate under license, PredBat will remain open source for personal use.

## Not sure whether it is worth it yet?

[What If](annual-prediction.md) projects a full year of electricity costs through the same
planning engine, comparing no PV or battery against PV alone, PV with a battery on a
timer, and PV with a battery run by Predbat — then works out the install cost and how long
each takes to pay back. It needs no hardware and no configured Predbat, so you can try
sizes and tariffs before buying anything.

## Taster

Once you are up and running you will get a chart that predicts your battery levels over time:

![image](https://github.com/springfall2008/batpred/assets/48591903/01ad36d0-bd2f-4552-96ff-395a4183225d)

You can also see this in a plan format predicting your overall costs and your carbon footprint (if enabled, UK only for now):

![image](https://github.com/springfall2008/batpred/assets/48591903/bac71e9d-6314-4487-a42a-2578acb4217a)

![image](https://github.com/springfall2008/batpred/assets/48591903/f3669da2-c2a4-40f0-b611-16b08bd20a2e)

You can see the cost over time for the plan that Predbat has made and also how it might turn out if your solar production (should you have solar)
is lower than expected or if you use a bit more energy than planned (10% scenario):

![image](https://github.com/springfall2008/batpred/assets/48591903/996ae721-dc93-4ed9-9897-be2bba495484)

You can see your energy rates over time and where the battery is being charged:

![image](https://github.com/springfall2008/batpred/assets/48591903/a09fb414-c2c1-4d2f-a264-9f38d156562a)

Power charts can show you how the prediction maps to your inverter:

![image](https://github.com/springfall2008/batpred/assets/48591903/a84c8de0-4f6a-48a6-81c8-09b0f7828563)

You can model iBoost or similar solar diverters, this will be shown on your plan and you can even use it to trigger smart devices e.g.
an immersion heater based on energy rates.

![image](https://github.com/springfall2008/batpred/assets/48591903/758d380c-4cfa-4e92-b53a-167496bf888c)

You can predict when your car will charge and use Predbat to schedule the cheapest car charging slots:

![image](https://github.com/springfall2008/batpred/assets/48591903/47178a50-0e6f-45ea-9972-a34f97ed94a7)

Charts can track your cost savings using Predbat and from having a PV and Battery system

![image](https://github.com/springfall2008/batpred/assets/48591903/78333838-e2a7-4050-90a7-641f1caf70d2)

The calibration chart is useful for tuning the model for things like inverter losses until it matches reality:

![image](https://github.com/springfall2008/batpred/assets/48591903/625d0ec3-181d-440c-be06-2cd912e28b6e)

Predbat can track your actual vs predicted energy usage and make real-time adjustments to the predictions if you use more or less:

![image](https://github.com/springfall2008/batpred/assets/48591903/1b3d7efd-b537-4c40-810d-c8770577ad98)

You can tune lots of parameters to match your system and needs:

![image](https://github.com/springfall2008/batpred/assets/48591903/35e20052-ddc3-4815-8f88-32b327ee3fc6)
![image](https://github.com/springfall2008/batpred/assets/48591903/f6b6930a-afd7-4f79-aa9b-477a6f9f0794)

You can also override the plan temporarily if you have a particular reason to:

![image](https://github.com/springfall2008/batpred/assets/48591903/c4b5fb58-d565-4569-9cfc-e91316ecc8b2)

Please read the documentation for more information!
