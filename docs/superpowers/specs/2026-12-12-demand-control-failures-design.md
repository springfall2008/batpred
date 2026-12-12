# Demand (Eco) mode control failures - design

## Intent

The control-failure monitor (`control_monitor.py`) only judges Charging, Exporting, Freeze charging and Freeze
exporting. In Demand (Eco) mode nothing is checked, so a battery that something else is holding - a VPP, the
vendor's own scheduler, a wrong work mode - goes unnoticed while Predbat believes it is self-consuming. The
control ledger cannot see this either: no setting changes, only the behaviour does.

In Demand the battery should cover house load (discharge roughly load - PV) and soak up spare solar (charge roughly
PV - load). This change detects sustained departures from that and reports them as control failures with mode
"Demand".

The first cut is a prototype to be checked against fleet data before the thresholds are trusted.

## Goals

- Detect, for the whole site, a fleet of batteries that sits idle for a 15-minute window in Demand while load - PV
  needs it to charge or discharge. Cross-charging between inverters is not a failure.
- Report it through the existing control-failure outputs: the `Warn: Control failure` log line, `predbat.control_failures`
  (events, `by_mode`), `predbat.control_failures_total`, the metrics and the Metrics view table.
- Log every judged window (pass or fail) with its integrals, so fleet logs can be used to tune the thresholds.

## Non-goals

- Taking control back (re-writing Eco/work mode). Report only.
- Per-inverter judgement. One site verdict; the event's inverter field is `"site"`.
- Judging Hold charging / Hold exporting, which are not Eco behaviour.

## Anti-goals

- False alarms. A failure here is noise on the dashboard and, on GE Cloud, a register re-read; the expensive mistake is
  flagging normal behaviour (tapering near full, reserve reached, cold battery, small loads under the inverter's dead
  band, kettle spikes). Thresholds stay conservative.

## Approaches considered

- **A. Integrate the live site power readings (chosen).** `fetch_inverter_data()` already sums `load_power`,
  `pv_power` and `battery_power` across inverters on every poll (~60 s and each plan cycle). Integrate expected and
  measured battery power over the window. Uses data every install has, reacts within the window, and lets the expected
  power be capped per reading before averaging.
- B. Deltas of energy counters (`load_today`, `pv_today`, import/export). Exact energy, but battery energy counters are
  not universal and cloud counters step on intervals often longer than 15 minutes - weakest exactly where VPP conflicts
  are most likely.
- C. Integrate grid power. Equivalent by energy balance, but `grid_power` is often not configured.

Chosen by the user: whole-site judgement, 15-minute integration, approach A.

## Design

**When the site is in Demand.** `execute_plan()` records a Demand expectation only when the final headline status is
exactly `Demand` and Predbat is controlling: no inverter has a monitor slot or a charge/export state, no Hold for car,
Hold for iBoost or Demand freeze-export, no timed pause, not read-only, no inverter calibrating, and charge or export
control is enabled (not Monitor mode). Anything else clears it, as the existing modes do.

**Window.** A window opens when Demand starts (after the existing grace, `GRACE_S`) and closes after 15 minutes of
elapsed time; the next opens straight after, for as long as Demand continues. Leaving Demand, or a gap between readings
longer than `MAX_GAP_S`, discards the open window. A reading is skipped (not integrated) when any inverter's
`battery_power_valid` is False. A window needs a minimum number of readings (about 8) to be judged.

**Per reading.** Battery power uses Predbat's convention (positive = discharging).
- measured `m` = site `battery_power`
- raw demand `e = load_power - pv_power`
- expected: if `e > 0`, `min(e, discharge capability)`, and 0 when SoC is at or near the reserve; if `e < 0`,
  `max(e, -charge capability)`, and 0 when the battery is full or near it. Capability is the summed per-inverter rate
  written, capped by the charge/discharge curve and battery temperature (as `expected_battery_rates()` does, without its
  export-headroom terms, which apply to forced export only).

Integrate `m` and expected over time (trapezoid or time-weighted, credit per gap capped at `MAX_GAP_S`) and divide by
the window's duration to get average watts `M` and `E`.

**Verdict for a window (revised after review, chosen by the user: idle only).** Only a fleet that sits idle for the
whole window is reported. Besides the net battery power, each reading records the fleet's gross activity: the sum of
every inverter's battery power ignoring direction. Cross-charging (one inverter charging from another) shows as large
gross activity and is never flagged; neither is a battery moving the wrong way or too much - those directional checks
produced systematic false alarms (missing load sensors, topping up near full, draining the last of the reserve band).
Every threshold is a named module constant and a placeholder until fleet data has been checked.
- Not judged when `|E|` is below a floor (placeholder 300 W).
- Idle (a failure): the average gross activity `G` is below a fraction (placeholder 25%) of `|E|`.
- Otherwise pass.

**Robustness (from review).**
- Demand is only judged where `load_power` and `pv_power` are configured; without them load - PV is not known.
- A gap between readings up to `DEMAND_MAX_GAP_S` (placeholder 360 s) is integrated, so a long plan run on a slow host
  does not discard every window; a longer gap discards the open window.
- A Demand expectation not refreshed by a plan run within `DEMAND_STALE_S` (placeholder 1800 s) expires.
- Holiday mode (`Demand (Holiday)`) is judged like Demand: the expectation uses measured load, not the plan's.

**Reporting.** The first failing window creates one event: `{"inverter": "site", "mode": "Demand", "slot_start":
<period start>, "slot_end": <window end>, "at", "requested_w": E, "measured_w": G, "verdict", "failed_minutes"}`.
Further failing windows extend it (updating the averages to the latest window) until a window passes; after a pass, the
next failure is a new, counted event, so a Demand period lasting days keeps counting. The first judged window of a
period (including one after a restart) extends an event restored from before it if that event ended within
`DEMAND_MERGE_S` (placeholder 3600 s), so a restart does not count a failure twice. `is_valid_event()` and the restore
accept the `"site"` inverter with the `Demand` mode only. The Warn line reads e.g.
`Warn: Control failure: site Demand 14:00-14:15 - batteries idle (40W moved) vs 1800W discharge expected (load - PV)`.
`failing()` covers a Demand period whose latest window, closed within the last two windows, failed.

## Constraints

- `control_monitor.py` stays free of engine dependencies; the Demand window logic lives there, fed numbers by
  `execute.py`.
- Unit tests for every new path (window integration, each verdict, exclusions, restore of a `"site"` event).
- Docs: `docs/output-data.md` control failure section and the Metrics view note in `docs/web-interface.md`.

## Left to the builder

- Exact SoC margins for "near reserve" and "near full", and the minimum reading count.
- Whether the window integration lives in `ControlMonitor` or a small helper class it owns.
