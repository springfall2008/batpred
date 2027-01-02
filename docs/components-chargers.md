# EV charger components

The components that connect Predbat directly to an EV charger. For setting each charger up for car charging, see [EV chargers](ev-chargers.md); for what components are and how to manage them, see [Predbat Components](components.md).

## Ohme Charger (ohme)

**Can be restarted:** Yes

### What it does (ohme)

Integrates with Ohme EV chargers to monitor charging sessions and coordinate charging with your energy tariff. Works particularly well with Intelligent Octopus to optimise charging times and costs.

### When to enable (ohme)

- You have an Ohme EV charger
- You want Predbat to factor in the charging plan within Ohme. On Octopus Intelligent GO the Ohme slots also bring the off-peak rate; on any other tariff they are used as car load only.

### Important notes (ohme)

- Requires your Ohme account credentials
- Can automatically manage Intelligent Octopus charging slots
- Monitors real-time charging status and energy consumption
- Publishes `sensor.predbat_ohme_energy_today`, the energy delivered to the car today, and wires it to `car_charging_energy` when `ohme_automatic` is set.
  See [Ohme charge energy](ev-chargers.md#ohme-charge-energy)
- With `ohme_automatic` set, the Ohme is always car 0, and chargers from the GivEnergy Gateway, GivEnergy Cloud, Hypervolt, myenergi and Wallbox are numbered after it. Predbat manages **num_cars** for you: a value in `apps.yaml` is a minimum.
  A **car_charging_now** you have set yourself is kept, unless the GivEnergy Gateway sets up a charger too, and a **car_charging_energy** is kept while the Ohme is the only charger Predbat sets up. A charger given a new number is not started or stopped until Predbat has made a new plan

### Holding a charger off for an export (ohme)

With **car_charging_cancel_for_export** on, Predbat holds the Ohme off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `ohme_control` off. It needs `ohme_automatic`, which registers the Ohme as car 0. It pauses the charger from 5 minutes before the slot, and resumes it at the end only if Predbat paused it. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

### Configuration Options (ohme)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `email` | String | Yes | - | `ohme_login` | Your Ohme account email address |
| `password` | String | Yes | - | `ohme_password` | Your Ohme account password |
| `ohme_automatic` | Boolean | No | `False` | `ohme_automatic` | Set to `true` to register the Ohme charger with Predbat as a car. Unless Predbat controls the charger (`ohme_control`), the car charging plan is taken from Ohme's own schedule |
| `ohme_control` | Boolean | No | `False` | `ohme_control` | Set to `true` to let Predbat start and stop the charger from its own plan. Requires `ohme_automatic`; released by read only mode |
| `ohme_automatic_octopus_intelligent` | Boolean | No | unset (auto-detect) | `ohme_automatic_octopus_intelligent` | Take the Intelligent car slots from Ohme. Omit the setting entirely to auto-detect it when `ohme_automatic` is on (it is used when the Octopus Intelligent device is the Ohme charger, not when it is the car), or give it `true`/`false` to override. Do not write `auto` - any text other than an on/off word is read as false |

---

## myenergi (myenergi)

**Can be restarted:** Yes

### What it does (myenergi)

Monitors myenergi Zappi EV chargers and Eddi hot water diverters, publishing their status, power and session energy as Predbat entities, and provides send-boost and cancel-boost controls.

Predbat supports both of myenergi's APIs:

- **Direct** (default) — HTTP digest authentication against `director.myenergi.net`, using your hub serial number and an API key you generate yourself. This is the same API the `ha-myenergi` Home Assistant integration uses, and any myenergi owner can set it up today.
- **Cloud OAuth** — the official 3rd party API at `api.s18.myenergi.net`. This needs credentials issued by myenergi through their partner registration process.

### When to enable (myenergi)

- You have a Zappi or an Eddi and want Predbat to account for their energy use when planning
- You want Predbat to publish sensors for their status, power and session energy
- You want to trigger or cancel a boost from Home Assistant

### Important notes (myenergi)

- With `myenergi_automatic` on (the default), Predbat sets these `apps.yaml` values for you. Your Zappis are added alongside any Ohme, GivEnergy Gateway, GivEnergy Cloud, Hypervolt and Wallbox chargers:
    - `num_cars` — raised to the number of chargers, even where your template sets it to 0. A value in `apps.yaml` is a minimum
    - `car_charging_energy` — every Zappi's session energy, so charging is subtracted from your house load rather than being learnt as base load. Ensure `switch.predbat_car_charging_hold` is on (it is by default) for that subtraction to take effect
    - `car_charging_planned` — every Zappi's plug status sensor, one entry per car, so Predbat knows when the car is plugged in and due to charge. The regex the `apps.yaml` templates ship for this key matches the third-party `ha-myenergi` integration's entity names, not the ones Predbat publishes, so without this Predbat would fall back to the `car_charging_threshold` heuristic
    - `car_charging_plugged` — every Zappi's `_plugged` binary sensor, one entry per car. It resets the [manual car SoC](car-charging.md#predbat-led-charging) when the car is unplugged, and lets Predbat track the SoC of a car with no `car_charging_soc`. It reads `unavailable` rather than `off` when the plug state is not known or is a fault, so a dropout does not reset the car
    - `car_charging_now` — every Zappi's power sensor, one entry per car, so a car counts as charging (or boosting) while its Zappi draws 500W or more. Predbat uses it to hold the house battery while the car charges and to check that Octopus Intelligent dispatches are really charging the car. If you have set `car_charging_now` yourself in `apps.yaml`, Predbat keeps yours
    - `iboost_energy_today` — the first Eddi's session energy (first by serial number). This feeds the iboost model, and it is also subtracted from your historical house load whenever `switch.predbat_iboost_energy_subtract` is on (the default), which happens whether or not iboost itself is enabled
- If you have an Eddi but charge your car with a different make of charger, set `myenergi_automatic_zappi` to `false`. It gates only the Zappi half, so `iboost_energy_today` is still wired from your Eddi while your Zappi contributes no car inputs and does not compete with the charger you actually use. The mirror case — a Zappi owner whose hot water diversion is handled elsewhere — is `myenergi_automatic_eddi: false`, which wires the Zappis but not `iboost_energy_today`. Turning `myenergi_automatic` off instead drops both halves
- Only Zappis that are online get a car. A Zappi that has died or been removed but is still listed on your myenergi account is left out, with a `Zappi ... is offline` warning in the log, so it cannot take car 0 from the Zappi you actually use. On the hub serial and API key connection, a Zappi counts as offline when it reports no plug state. On the OAuth connection, myenergi's own online flag decides
- Auto-configuration runs after the first poll that returns devices, and again whenever the set of online Zappis or the Eddi used for `iboost_energy_today` changes, so a Zappi that dies, comes back or is added, or an Eddi added later, re-wires without a restart. A Zappi that was online keeps its car for 8 hours after it stops reporting, so a Wi-Fi dropout or a myenergi outage does not renumber your cars, and gets it back as soon as it reports again. When each Zappi was last online is saved, so a restart during a dropout does not cost it its car either. A Zappi or Eddi that briefly drops out of myenergi's replies is likewise kept, with its last reading, for up to 8 hours, so one missed reply cannot move `iboost_energy_today` to a different Eddi
- If you set `car_charging_planned` yourself in `apps.yaml`, Predbat logs a note and replaces the entry in the Zappi's place. Entries for a car you wire up by hand, listed after the chargers, are kept - see [the example](car-charging.md#adding-a-car-by-hand-beside-a-discovered-charger)
- Predbat's shipped `car_charging_planned_response` list covers the plug states a Zappi reports when the car is connected, including `ev ready to charge`. If you maintain your own list, add that value or Predbat will treat a car that is plugged in and waiting as not planned to charge
- Boosting a Zappi is only accepted by myenergi while it is in Eco or Eco+ mode
- Set `myenergi_enable_controls` to `false` for monitor-only operation — the boost switches are still published but stop responding

### Configuration Options (myenergi)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `auth_method` | String | No | `direct` | `myenergi_auth_method` | `direct` (local digest API) or `oauth` (official cloud API) |
| `hub_serial` | String | No | - | `myenergi_hub_serial` | Hub serial number — required when `auth_method` is `direct`. It is the API login rather than a device filter, so it cannot default to all devices; one serial reads every device on the account. With no hub, use the serial the API key was generated against |
| `api_key` | String | No | - | `myenergi_api_key` | API key generated at myaccount.myenergi.com — required when `auth_method` is `direct` |
| `key` | String | No | - | `myenergi_key` | OAuth access token, cloud transport |
| `token_hash` | String | No | - | `myenergi_token_hash` | OAuth refresh token hash, used to refresh `key` automatically. At least one of `key` or `token_hash` is required when `auth_method` is `oauth` |
| `token_expires_at` | String | No | - | `myenergi_token_expires_at` | OAuth access token expiry, used to trigger a refresh |
| `automatic` | Boolean | No | true | `myenergi_automatic` | Set to `false` to stop Predbat adding your Zappis as cars (`num_cars`, `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_power` and `car_charging_now`) and wiring your Eddi into `iboost_energy_today` automatically |
| `automatic_zappi` | Boolean | No | true | `myenergi_automatic_zappi` | Set to `false` to wire only the Eddi half of the automatic configuration, leaving your Zappis out of `num_cars`, `car_charging_energy`, `car_charging_planned`, `car_charging_plugged`, `car_charging_now` and `car_charging_power`. Separate from `automatic` because the Zappi half registers a car |
| `automatic_eddi` | Boolean | No | true | `myenergi_automatic_eddi` | Set to `false` to wire only the Zappi half of the automatic configuration, leaving your Eddi out of `iboost_energy_today`. Separate from `automatic` so either device kind can be excluded on its own |
| `enable_controls` | Boolean | No | true | `myenergi_enable_controls` | Set to `false` for monitor-only operation |
| `poll_seconds` | Integer | No | 60 | `myenergi_poll_seconds` | Poll interval in seconds, rounded to the nearest whole multiple of 60, minimum 60 and maximum 1800 (a longer gap would make Predbat's own health check report the component as failed) |
| `zappi_control` | Boolean | No | false | `myenergi_zappi_control` | Set to `true` to let Predbat drive your Zappi from its car charging plan — see [Zappi charge control](#zappi-charge-control-myenergi) |

The component only starts when at least one of `myenergi_api_key`, `myenergi_key` or `myenergi_token_hash`
is set. That test is a plain any-of and does not look at `myenergi_auth_method`, so a credential belonging
to the transport you did not select still starts the component — it then logs which setting is missing
rather than failing silently.

Example for the direct transport:

```yaml
myenergi_hub_serial: '12345678'
myenergi_api_key: !secret myenergi_api_key
```

### How to get your API key (myenergi)

1. Sign in at <https://myaccount.myenergi.com>.
2. Open **Advanced** then **API Key**.
3. Generate a key for your hub and copy it.
4. Your hub serial number is printed on the hub and shown in the myenergi app. If you have no hub, use the serial of the device
   acting as one — the Zappi or Eddi you generated the key against. Either way a single serial is enough, because it is the
   login for the account rather than a choice of which device to read: Predbat discovers every Zappi and Eddi behind it.

### Published entities (myenergi)

Per Zappi (`{sn}` is the device serial number):

- `sensor.predbat_myenergi_zappi_{sn}_status`, `_mode`, `_plug_status`, `_power`, `_session_energy`
- `binary_sensor.predbat_myenergi_zappi_{sn}_charging`, `_plugged`
- `switch.predbat_myenergi_zappi_{sn}_boost`, `number.predbat_myenergi_zappi_{sn}_boost_energy`

Per Eddi:

- `sensor.predbat_myenergi_eddi_{sn}_status`, `_power`, `_session_energy`, `_temp_1`, `_temp_2`
- `switch.predbat_myenergi_eddi_{sn}_boost`, `number.predbat_myenergi_eddi_{sn}_boost_minutes`

The Eddi temperature sensors are only published when a probe is connected.

With exactly one Eddi, Predbat also publishes `sensor.predbat_eddi` even when
`eddi_charge` is off. Its state is the device status or `unavailable` without a
fresh reading. The attributes are:

- `power_w` (watts), `probe_1` and `probe_2` (°C where connected), and `boost` (boost active).
- `reported_at` is the [UTC device report time](https://myenergi.info/viewtopic.php?p=4749).
  A reading must be less than three minutes old and at most 30 seconds ahead.
- `can_boost` indicates a fresh, online direct connection with automatic Eddi setup,
  charge window control and device controls enabled, no active hold and smart iBoost off.
  A boost still requires `eddi_charge`, a charging plan and an idle first heater.
  If [heater priority or timed boost status](https://myenergi.info/viewtopic.php?p=49555)
  is missing, Predbat skips the boost.

#### Boost hot water while the battery charges

With one automatically configured Eddi on the direct API, enable `switch.predbat_eddi_charge` to follow PredBat battery charging. This is off by default. It uses the iBoost power and daily energy limits. The defaults are 2,400 W and 3 kWh per day. Enable iBoost to adjust these limits for your immersion heater. Leave smart iBoost scheduling off and check that heater 1 has priority. The automatic plan needs a day of metered Eddi history to establish daily consumption.

Set `select.predbat_eddi_pause_start` and `select.predbat_eddi_pause_end` in local time. The default pause runs from 23:30 to 05:30. Equal times remove the pause. Use the pause to leave an overnight timer to the Eddi.

PredBat needs charge window control, device controls enabled and a fresh reading. During a planned charge it checks that the battery is taking more than 100 W. If the Eddi is paused and heater 1 is idle, PredBat can request a timed boost for the whole minutes left in the five-minute slot. Switching off prevents new boosts. A boost already sent expires on its own. If a confirmed boost stops early, PredBat waits until the end of the current charge window before trying again. This hold is in memory and clears on restart. PredBat leaves existing timers, manual boosts and solar diversion alone.

### Controls (myenergi)

Turning a boost switch on sends a boost of the amount selected on the companion number entity — kWh for a Zappi, minutes for an Eddi. Turning it off cancels the boost. The switch state is read back from the device, so a boost started or stopped in the myenergi app is reflected here too.

myenergi only accepts a Zappi boost while the charger is in Eco or Eco+ mode. Predbat checks that one condition before calling, and logs a warning instead. Every other reason a boost can be refused — an Eddi already at its maximum tank temperature, for instance — is only discovered from myenergi's reply, so Predbat issues the call and logs `myenergi: control failed` when it comes back refused. The switch reverts to the device's real state on the next poll either way.

Not implemented in this release: priority, minimum green level, phase setting, and charging schedules. These exist on the transport interface as reserved methods, ready for a later release, and nothing in Predbat calls them — there is no entity or service that can reach them, so there is nothing for you to try. If a future release wires one up before it is implemented, it warns once per control rather than failing silently. Super schedules, managed mode and Libbi batteries are out of scope entirely for this release; the component only supports Zappi and Eddi devices and does not expose any control surface for them.

### Zappi charge control (myenergi)

With Zappi control on, Predbat drives your Zappi from the car charging plan it has already worked out, instead of you scheduling the charge on the Zappi itself. It is off unless you set `myenergi_zappi_control: true`.

Inside a planned charging window Predbat puts the Zappi in **Fast**, and outside one it puts it in **Stopped**. Fast is used because the window was chosen for its electricity rate rather than for sunshine — Eco or Eco+ would only charge from surplus, and the car would not get what the plan assumed.

Each Zappi follows its own car. Your online Zappis are numbered in serial number order, alongside any other chargers Predbat adds (the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox), and the log says which car each charger is. A Zappi given a new number is not started or stopped until Predbat has made a new plan. An offline Zappi is skipped, as described under "Important notes (myenergi)" above.

Predbat re-checks the Zappi every minute. If the mode is changed in the myenergi app while Predbat is in control, it is put back — otherwise control would drift away silently.

#### The control switch

A `switch.predbat_myenergi_zappi_control` entity appears once Zappi control is on. It starts **on**, and turning it off hands your Zappi back without editing `apps.yaml`. The setting is remembered across restarts, so a restart will not quietly take control back.

#### When Predbat hands the Zappi back

Predbat releases the Zappi when the control switch is turned off, or when Predbat itself is put in read only mode. Releasing restores the mode the Zappi was in before Predbat first changed it, which is remembered across restarts, falling back to **Eco+** when there is nothing saved. It deliberately does not simply stop sending commands, because Predbat may have left the Zappi Stopped and walking away would leave the car unable to charge.

#### Two things to expect

Charge control needs `myenergi_automatic` and `myenergi_automatic_zappi`, because it is that configuration which establishes which Zappi belongs to which car. It also needs `myenergi_enable_controls`. If any of them is off, Predbat logs which one and leaves the Zappi alone.

While Predbat is in control the Zappi is in Fast or Stopped, and myenergi only accepts a boost in Eco or Eco+ — so the manual boost switch will refuse for as long as control is on. Turn the control switch off if you want to boost by hand.

Outside a planned window the Zappi is Stopped, which means it will not divert surplus solar to the car either. If you would rather keep solar diversion, leave `myenergi_zappi_control` off and let the Zappi run its own modes.

### Holding a charger off for an export (myenergi)

With **car_charging_cancel_for_export** on, Predbat holds a Zappi off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `myenergi_zappi_control` off. It needs `myenergi_automatic` with the Zappi and `myenergi_enable_controls`. It sets the Zappi to Stopped from 5 minutes before the slot, and puts back the mode it had at the end - Eco+ in place of Fast, which would start a grid charge outside a dispatch. A Zappi you had Stopped stays Stopped. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

### Known limitation (myenergi)

The session energy sensors reset to zero when a charging or heating session ends. Predbat expects that: it treats these sensors as incrementing counters and rebases the series whenever it sees one reset, so both the per-minute load subtraction and the daily `iboost_today` total come out right across any number of sessions in a day.

The one case it cannot see is a small session. A drop of less than 1 kWh is smoothed over as a dip in the data rather than treated as a reset, so a session that finishes below roughly 1 kWh — a short top-up, or a brief Eddi diversion — can be missed and its energy left out of the day's figures. A reading of zero between the sessions does not help, because the dip is smoothed away before the reset is looked for. That applies equally to `car_charging_energy` and to `iboost_today`. In practice it is a fraction of a kWh, and the planner mostly cares about the larger sessions, but the daily totals can read slightly low if your Zappi or Eddi does a lot of very short sessions.

### Testing your configuration (myenergi)

You can test either transport independently of Predbat:

```bash
cd /app_configs/6adb4f0d_predbat
python3 myenergi.py --hub-serial YOUR_HUB_SERIAL --api-key YOUR_API_KEY
```

Add `--boost zappi` or `--boost eddi` (with `--amount`) to send a test boost, or `--cancel-boost zappi`/`--cancel-boost eddi` to cancel one. Use `--token` in place of `--hub-serial`/`--api-key` to test the cloud OAuth transport instead.

To try the charge control commands against a real Zappi without enabling the feature, `--start-charge` puts it in Fast exactly as a planned window does, `--stop-charge` puts it in Stopped as being outside one does, and `--release` puts it back in Eco+ as handing it back does. Run the command again with no action to see the mode that took effect.

Note `--stop-charge` leaves the Zappi stopped, so remember to `--release` it afterwards or set the mode you want in the myenergi app.

---

## Wallbox Charger (wallbox)

Talks directly to the Wallbox cloud, so it works with or without Home Assistant. It monitors every charger on your Wallbox account, can register them with Predbat as cars, and can pause and resume them from Predbat's car charging plan.

### Setting it up (wallbox)

1. You need the email address and password of your Wallbox account, the ones you use in the Wallbox app or at <https://my.wallbox.com>. Predbat signs in with a password, so an account that only signs in through Google or Apple needs a password set first.
2. Put the two values in `secrets.yaml`:

    ```yaml
    wallbox_username: "you@example.com"
    wallbox_password: "your-wallbox-password"
    ```

3. Add the component to `apps.yaml`:

    ```yaml
      wallbox_username: !secret wallbox_username
      wallbox_password: !secret wallbox_password
    ```

4. Restart Predbat. Within a minute the entities below appear for every charger on the account, and the log shows the **car_charging_** settings Predbat has made for you. If sign in fails, the log says `wallbox: sign in failed` and the component shows as failed.
5. Decide who controls charging:

    - **Monitoring only** (the default). Predbat sees the charger and removes car charging from its house load, but something else decides when the car charges: the Wallbox app's schedule, your car, or your energy supplier.
    - **Predbat-led charging.** Add `wallbox_control: True` and Predbat pauses and resumes the charger from its own car charging plan. See [Predbat-led charging](#predbat-led-charging-wallbox) below.
    - **Octopus Intelligent Go, or any other OCPP backend.** A charger an OCPP backend runs is left to it whatever `wallbox_control` says. If instead Octopus drives your car (a Volkswagen or BMW linked to Octopus, say), Predbat leaves the Wallbox alone by default, and in expert mode **switch.predbat_octopus_intelligent_charger_follows_car** has it let the car charge only during Octopus's dispatches. See [Octopus Intelligent and charger control](ev-chargers.md#octopus-intelligent-and-charger-control).

If you previously pointed **car_charging_energy**, **car_charging_planned** or **car_charging_now** at the Home Assistant Wallbox integration's sensors, you can remove those lines: with `wallbox_automatic` on, Predbat uses its own Wallbox entities and logs a note when it replaces a setting of yours.

### Trying it from the command line (wallbox)

You can check your credentials and see exactly what Predbat would publish without changing your configuration. From the `apps/predbat` directory:

```bash
python3 wallbox.py --username you@example.com
```

It asks for your Wallbox password, so the password never appears in your shell history. For a script you can pass `--password` instead. It then signs in, runs one cycle and prints every entity, the **car_charging_** settings it would make, and a summary line per charger. Add `--raw` to print each charger's full status as Wallbox sends it, which is the most useful thing to attach to a bug report; remove serial numbers and names first.

To try a control by hand, add one of `--pause`, `--resume`, `--resume-schedule`, `--lock`, `--unlock`, `--max-current <amps>` or `--eco-smart <off|eco_mode|full_solar>`, with `--charger <id>` to choose a charger other than the first. The charger's state is printed again a few seconds later so you can see whether it took effect.

`--ocpp <on|off>` connects the charger to its OCPP backend or hands it to the Wallbox cloud, then prints the connection type and `connectionStatus` (4 is connected); the password is never printed.

`--force-hold <minutes>` runs the force hold described under [Holding a charger off for an export](#holding-a-charger-off-for-an-export-wallbox) by hand: it switches on **car_charging_cancel_for_export**, publishes one cancelled window of that length for the chosen charger and then polls every 30 seconds, printing the charger and the hold, until the charger is handed back. Press Ctrl-C once to end the window early and hand the charger back; Predbat keeps polling until the hand-back is confirmed, which can take a few minutes. A second Ctrl-C gives up, and a process that is killed cannot hand back (nothing is saved between runs), so if the charger is left off OCPP run `--ocpp on`. Try it with the car plugged in but outside an Octopus dispatch first.

### What it publishes (wallbox)

For each charger, with `<id>` being the Wallbox charger id:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_wallbox_<id>_status` | Charger status, e.g. `Charging`, `Paused`, `Waiting for car demand`, `Ready`. Its `operation_mode` attribute reads `ocpp` when an OCPP backend, such as Octopus for Intelligent Octopus Go, is running the charger. The `timezone`, `country` and `zipcode` attributes give the charger's location as set in the Wallbox app. `software_version`, `software_latest_version` and `software_update_available` show the installed firmware and whether Wallbox has a newer one |
| `sensor.predbat_wallbox_<id>_power` | Charging power in W |
| `sensor.predbat_wallbox_<id>_session_energy` | Energy added in the current session in kWh; resets with each session |
| `binary_sensor.predbat_wallbox_<id>_connected` | On while a car is plugged in |
| `binary_sensor.predbat_wallbox_<id>_plugged` | On while a car is plugged in, off only when the status is `Ready` or `Locked` with no car, and `unavailable` for `Disconnected`, an error, an update or a status that is not known |
| `binary_sensor.predbat_wallbox_<id>_charging` | On while the car is charging |
| `switch.predbat_wallbox_<id>_charging` | Turn off to pause charging, on to resume a paused session |
| `switch.predbat_wallbox_<id>_locked` | Lock or unlock the charger |
| `switch.predbat_wallbox_<id>_ocpp` | Connect the charger to its OCPP backend (on) or hand it back to the Wallbox cloud (off) |
| `number.predbat_wallbox_<id>_max_charging_current` | Maximum charging current in A |
| `select.predbat_wallbox_<id>_eco_smart` | Eco-Smart mode: `off`, `eco_mode` or `full_solar`. Only on chargers with Eco-Smart |

Each entity's friendly name includes the name you gave the charger in the Wallbox app, for example `Wallbox Garage Power`, so two chargers are easy to tell apart. The entity ids use the charger id, which does not change if you rename the charger.

Wallbox chargers cannot report the car's state of charge, so there is no battery sensor.

A charger run by an OCPP backend is held locked by that backend, and unlocking it from Predbat or the Wallbox app has no effect: the controls below will not work on it, and the backend decides when the car charges.

A locked charger cannot be paused or resumed: Wallbox refuses both. Predbat therefore does not send them while the charger is locked, and logs a warning asking you to unlock it with `switch.predbat_wallbox_<id>_locked` or in the Wallbox app. Wallbox can also refuse a control for other reasons, such as a resume with nothing paused, or an account without admin rights over the charger. When that happens Predbat logs a warning with the reason Wallbox gave, and monitoring carries on.

### Automatic configuration (wallbox)

With `wallbox_automatic` on (the default), Predbat adds every Wallbox charger to **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now**, and manages **num_cars** for you: a value in `apps.yaml` is a minimum. Your Wallbox chargers are numbered in order of their id, and a charger added to the account while Predbat is running goes after them. A charger that cannot be read keeps its place. Chargers from Ohme, the GivEnergy Gateway, GivEnergy Cloud, Hypervolt and myenergi are added too, numbered the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox, and the log says which car each charger is. A car you wire up by hand must be listed after the discovered chargers' own entries, with **num_cars** counting it - see [the example](car-charging.md#adding-a-car-by-hand-beside-a-discovered-charger). A car from Octopus Intelligent or Kraken takes the first number, so with two chargers it may be matched to the wrong one. A **car_charging_now** you have set yourself is kept.

Predbat does not set **car_charging_soc**. If you want Predbat to plan to a target charge level, set it from your car's own integration.

### Predbat-led charging (wallbox)

Set `wallbox_control: True` to let Predbat pause and resume each charger from its own car charging plan. It needs `wallbox_automatic`. While it is active Predbat publishes `switch.predbat_wallbox_control`, which you can turn off to hand the chargers back at any time; read only mode does the same.

- Inside a planned car charging slot a paused charger is resumed.
- Outside a slot a charging charger is paused.
- When control is released, any charger Predbat paused is resumed and returned to its own Wallbox schedule. This includes after a restart, and after `wallbox_control` is turned off.
- `switch.predbat_wallbox_guest_charging` hands the chargers back so a visitor's car can charge - see [Guest charging](ev-chargers.md#guest-charging).

Things to know:

- Wallbox can only pause a charger once it is charging, so a car plugged in outside a slot draws power until Predbat's next poll (two minutes by default).
- Clear any schedule set in the Wallbox app. A charger that Wallbox is holding in `Scheduled` will not charge in a Predbat slot.
- While Predbat-led charging is on, Predbat resumes a paused charger inside a planned slot even if you paused it yourself. Turn `switch.predbat_wallbox_control` off first if you want it to stay paused.
- Predbat-led charging is disabled for a charger run by an OCPP backend (its status sensor's `operation_mode` reads `ocpp`). The backend decides when that charger charges, so Predbat leaves it alone and logs a warning once. Other chargers on the account are still controlled.
- Predbat never unlocks a locked charger, and cannot pause or resume one. While a charger is locked Predbat-led charging leaves it alone and logs a warning once. A charger Predbat had paused is resumed once you unlock it.
- Some cars go to sleep when charging is paused and do not wake when it is resumed. If yours does, Predbat-led charging will not suit it.

### Holding a charger off for an export (wallbox)

`switch.predbat_wallbox_<id>_ocpp` shows whether the charger is run by an OCPP backend, such as Octopus for Intelligent Octopus Go, and turning it off hands the charger to the Wallbox cloud. Predbat uses the same switch when it holds a charger off.

When **car_charging_cancel_for_export** is on and the plan cancels a car charging slot so the battery can export, Predbat holds that car's charger off for the cancelled slot, starting 5 minutes ahead. This works whoever would otherwise charge the car, Octopus included, and it does not need `wallbox_control`, but it does need `wallbox_automatic`, which is what makes each charger its own car. Telling Octopus to suspend does not stop a Pulsar, so Predbat does what stops it:

- A charger run by an OCPP backend is switched off OCPP first, then paused once it reports it has left OCPP mode. The backend can no longer start the charge.
- Any other charger is paused. One you had already paused is left paused, and is not resumed when the hold ends.
- At the end of the hold, or if the switch is turned off, Predbat goes read only or guest charging is turned on, an OCPP charger is switched back on and its backend restarts the charge by itself; any other charger Predbat paused is resumed and handed back to its own schedule and Eco-Smart, as at the end of Predbat-led charging. The hand-back is retried until the charger confirms it. Reconnecting to OCPP took about 2.5 minutes in testing, and Wallbox can answer the first attempt with an error, which is retried.

Things to know:

- Wallbox's cloud, and the Home Assistant Wallbox integration, can go on showing `Charging` for minutes after the charger has stopped. Predbat reads the charger afresh each cycle during a hold and tolerates this, but the sensor lags.
- **car_charging_cancel_for_export** is off by default. With it on, the plan cancels a slot only when the export over it is worth more than buying the car's energy back (at least a full-rate charge for the slot) at 1.1 times the peak import rate, which in practice means events such as saving sessions, so most days nothing is held. With **car_charging_cancel_export_rate** set, a slot under a high enough export rate can be cancelled on an ordinary day, see [Cancelling for a high export rate](car-charging.md#cancelling-for-a-high-export-rate). The cancelled slots are listed in the `cancelled_for_export` attribute of the car's slot sensor; see [Cancelling a car slot for an export](car-charging.md#cancelling-a-car-slot-for-an-export).
- While Predbat is in read only mode or guest charging is on, the plan does not count the car as one a Wallbox can hold, so its slots are not cancelled unless Predbat leads its charging.
- A car that is unplugged is not held, and nor is one while guest charging is on.

### Configuration Options (wallbox)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `wallbox_username` | Your Wallbox account email address |
| `password` | String | Yes | - | `wallbox_password` | Your Wallbox account password |
| `automatic` | Boolean | No | `True` | `wallbox_automatic` | Register the chargers with Predbat as cars |
| `wallbox_control` | Boolean | No | `False` | `wallbox_control` | Let Predbat pause and resume the chargers from its own plan. Requires `wallbox_automatic`; released by read only mode |
| `poll_seconds` | Integer | No | `120` | `wallbox_poll_seconds` | How often to poll Wallbox, 60 to 1800, in steps of 60 |

---

## Hypervolt Charger (hypervolt)

Talks directly to the Hypervolt cloud, so it works with or without Home Assistant. It monitors every charger on your Hypervolt account, can register them with Predbat as cars, and can stop and start them from Predbat's car charging plan.

Hypervolt publishes no API. This component uses the one the community [Home Assistant Hypervolt integration](https://github.com/gndean/home-assistant-hypervolt-charger) uses, so a change on Hypervolt's side can break both.

### Setting it up (hypervolt)

1. You need the email address and password of your Hypervolt account, the ones you use in the Hypervolt app.
2. Put the two values in `secrets.yaml`:

    ```yaml
    hypervolt_username: "you@example.com"
    hypervolt_password: "your-hypervolt-password"
    ```

3. Add the component to `apps.yaml`:

    ```yaml
      hypervolt_username: !secret hypervolt_username
      hypervolt_password: !secret hypervolt_password
    ```

4. Restart Predbat. Within a minute the entities below appear for every charger on the account, and the log shows the **car_charging_** settings Predbat has made for you. If sign in fails, the log says `hypervolt: sign in failed` and the component shows as failed.
5. Decide who controls charging:

    - **Monitoring only** (the default). Predbat sees the charger and removes car charging from its house load, but the Hypervolt app's schedule, your car or your energy supplier decides when the car charges.
    - **Predbat-led charging.** Add `hypervolt_control: True` and Predbat stops and starts the charger from its own car charging plan. See [Predbat-led charging](#predbat-led-charging-hypervolt) below.
    - **Octopus Intelligent Go.** What `hypervolt_control` does depends on whether Octopus drives your Hypervolt or your car. If the Hypervolt is your Intelligent device, Predbat leaves it to Octopus - provided Predbat can tell, which needs Predbat's own Octopus or Kraken component: with the Octopus Energy integration, or while the component is still finding your devices after a restart, `hypervolt_control: True` is taken to mean the Hypervolt is not the Octopus device, so leave it off if it is. If your car is (a Volkswagen or BMW linked to Octopus, say), Predbat leaves the Hypervolt alone by default, and in expert mode **switch.predbat_octopus_intelligent_charger_follows_car** has it let the car charge only during Octopus's dispatches. See [Octopus Intelligent and charger control](ev-chargers.md#octopus-intelligent-and-charger-control).

If you previously pointed **car_charging_energy**, **car_charging_planned** or **car_charging_now** at the Home Assistant Hypervolt integration's sensors, you can remove those lines and the start/stop automation: with `hypervolt_automatic` on, Predbat uses its own Hypervolt entities and logs a note when it replaces a setting of yours.

### Trying it from the command line (hypervolt)

From the `apps/predbat` directory:

```bash
python3 hypervolt.py --username you@example.com --raw
```

It asks for your Hypervolt password, so the password never appears in your shell history. It signs in, connects to every charger, listens for 20 seconds (`--wait` changes this) and prints a summary line per charger. `--raw` prints every message sent and received, with your access token hidden, which is the most useful thing to attach to a bug report; remove charger ids and names first.

To try a control by hand, add one of `--stop`, `--start`, `--max-current <amps>` or `--mode <boost|eco|super_eco|super_eco_battery_safe>`, with `--charger <id>` to choose a charger other than the first.

### What it publishes (hypervolt)

For each charger, with `<id>` being the Hypervolt charger id:

| Entity | Description |
| ------ | ----------- |
| `sensor.predbat_hypervolt_<id>_status` | `charging`, `connected` (a car is plugged in), `stopped` (charging has been stopped, by you or by Predbat), `disconnected` or `unknown`. Attributes give the model, name, firmware, charge mode details, the raw `release_state` and `pilot_status`, the lock state, and `stale`, which is true when the charger has sent nothing for four minutes |
| `sensor.predbat_hypervolt_<id>_power` | Charging power in W |
| `sensor.predbat_hypervolt_<id>_session_energy` | Energy added in the current session in kWh. Where the charger sends a session id (V2) it keeps the last session's value until the next session starts, rather than going `unknown`. A charger on the V3 API sends no session id and reports 0 when charging stops (seen on a Home 3 Pro, firmware 4009), so on the V3 API any reading below the held value starts a new session and the sensor returns to 0 at a stop. After Predbat restarts it reads `unavailable` until the charger next reports the session's energy (on an idle charger that sends nothing, until its next charge), rather than 0, so a restart part-way through a charge doesn't count the session's energy twice |
| `binary_sensor.predbat_hypervolt_<id>_connected` | On while a car is plugged in. A charger that has not yet reported its cable since Predbat started shows on while charging and `unavailable` otherwise |
| `binary_sensor.predbat_hypervolt_<id>_plugged` | The cable alone: on or off from the charger's report, `unavailable` until it has reported |
| `binary_sensor.predbat_hypervolt_<id>_charging` | On while the car is charging |
| `switch.predbat_hypervolt_<id>_charging` | Turn off to stop charging, on to let the charger charge again. With Predbat-led charging on, Predbat sets it from its plan within a minute |
| `number.predbat_hypervolt_<id>_max_charging_current` | Maximum charging current, 6 to 32 A |
| `select.predbat_hypervolt_<id>_charge_mode` | Charge mode: `boost`, `eco` or `super_eco`, plus `super_eco_battery_safe` on chargers that offer it |

Each entity's friendly name includes the name you gave the charger, so two chargers are easy to tell apart. The entity ids use the charger id, which does not change.

A Hypervolt cannot report the car's state of charge, so there is no battery sensor.

Hypervolt 2.0 chargers on older firmware cannot report a car that is plugged in but not charging, so their `_connected` sensor is on only while they charge. See [Hypervolt direct integration](ev-chargers.md#hypervolt-car-charger-direct-integration) for what to do about it.

### Automatic configuration (hypervolt)

With `hypervolt_automatic` on (the default), Predbat adds every Hypervolt charger to **car_charging_energy**, **car_charging_planned**, **car_charging_plugged**, **car_charging_power** and **car_charging_now**, and manages **num_cars** for you: a value in `apps.yaml` is a minimum. Your Hypervolt chargers are numbered in order of their id, and a charger added to the account while Predbat is running goes after them. A charger that cannot be read keeps its place. Chargers from Ohme, the GivEnergy Gateway, GivEnergy Cloud, myenergi and Wallbox are added too, numbered the Ohme first, then the GivEnergy Gateway's, GivEnergy Cloud, Hypervolt, myenergi and Wallbox, and the log says which car each charger is. A car you wire up by hand must be listed after the discovered chargers' own entries, with **num_cars** counting it - see [the example](car-charging.md#adding-a-car-by-hand-beside-a-discovered-charger). A car from Octopus Intelligent or Kraken takes the first number, so with two chargers it may be matched to the wrong one. A **car_charging_now** you have set yourself is kept.

Predbat does not set **car_charging_soc**. If you want Predbat to plan to a target charge level, set it from your car's own integration.

### Predbat-led charging (hypervolt)

Set `hypervolt_control: True` to let Predbat stop and start each charger from its own car charging plan. It needs `hypervolt_automatic`. While it is active Predbat publishes `switch.predbat_hypervolt_control`, which you can turn off to hand the chargers back at any time; read only mode does the same.

- Inside a planned car charging slot, a stopped charger is let charge again.
- Outside a slot, a charger with a car plugged in is stopped, whether or not the car has started charging, so a car plugged in outside a slot is stopped within a minute.
- When control is released, every charger Predbat stopped is let charge again, which hands it back to its own charge mode and schedule. A charger Predbat stopped is also let charge again when the car is unplugged, so the next car is not held.
- `switch.predbat_hypervolt_guest_charging` hands the chargers back so a visitor's car can charge - see [Guest charging](ev-chargers.md#guest-charging).
- Keep the Hypervolt app closed while Predbat is in control. Opening it re-applies the charger's settings and can stop or start a charge, which Predbat then puts back.
- A charger Predbat has stopped reads as connected until it reports otherwise, so its car keeps its plan and is started in the next slot.

Things to know:

- Put the charger in `boost` mode and turn off any schedule in the Hypervolt app. A schedule makes the charger wait for its own times even inside a Predbat slot, and the Eco modes only charge from spare solar.
- While Predbat-led charging is on, Predbat follows its plan over the charge switch: it lets a stopped charger charge inside a planned slot even if you stopped it yourself, and stops a car you started outside a slot within a minute. Turn `switch.predbat_hypervolt_control` off first if you want to stop or start the charger by hand.
- Some cars go to sleep when charging is stopped and do not wake when it is allowed again. If yours does, Predbat-led charging will not suit it.

### Holding a charger off for an export (hypervolt)

With **car_charging_cancel_for_export** on, Predbat holds a Hypervolt off for a slot the plan cancels for an export, including a car Octopus Intelligent charges and with `hypervolt_control` off. It needs `hypervolt_automatic`, which ties each charger to its car. It stops the charger from 5 minutes before the slot, and lets it charge again at the end only if Predbat stopped it. This has not been tested with Octopus Intelligent on real hardware; see [Holding the charger off](car-charging.md#holding-the-charger-off).

If Super Eco starts charging outside a planned slot, see [Solar charging of an EV during forced battery export](car-charging-solar.md#solar-charging-of-an-ev-during-forced-battery-export).

### Configuration Options (hypervolt)

| Option | Type | Required | Default | Config Key | Description |
| ------ | ---- | -------- | ------- | ---------- | ----------- |
| `username` | String | Yes | - | `hypervolt_username` | Your Hypervolt account email address |
| `password` | String | Yes | - | `hypervolt_password` | Your Hypervolt account password |
| `automatic` | Boolean | No | `True` | `hypervolt_automatic` | Register the chargers with Predbat as cars |
| `hypervolt_control` | Boolean | No | `False` | `hypervolt_control` | Let Predbat stop and start the chargers from its own plan. Requires `hypervolt_automatic`; released by read only mode |

---
