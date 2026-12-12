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

- Detect, for the whole site, a battery that over a 15-minute window in Demand goes the wrong way, delivers much less
  than load - PV asks for, or moves much more than it (something force-charging or force-exporting).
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

**Verdict for a window.** Every threshold is a named module constant: the values below are placeholders for the
prototype and are expected to change once fleet data has been checked.
- Not judged when `|E|` is below a floor (placeholder 300 W) unless the "too big" rule applies.
- Wrong way: the net averages have opposite signs - net charging when it should be net discharging, or the reverse.
  Only a noise floor applies to `|M|` (placeholder 100 W) so meter noise around zero is not read as a direction.
- Too small: same sign and `|M|` below a fraction of `|E|` (placeholder 25%).
- Too big: `|M - E|` above a margin (placeholder 1000 W) and `|M|` above a multiple of `|E|` (placeholder 2x) - battery
  force-charging from grid or force-exporting.

**Reporting.** The first failing window in a Demand period creates one event:
`{"inverter": "site", "mode": "Demand", "slot_start": <period start>, "slot_end": <window end>, "at", "requested_w": E,
"measured_w": M, "failed_minutes"}`. Later failing windows in the same period extend `slot_end` and `failed_minutes`
rather than adding events, so a period is counted once, as slots are today. `is_valid_event()` and the restore accept
the `"site"` inverter and the `Demand` mode; the dashboard already prints the inverter field verbatim. `format_failure()`
gets a Demand wording, e.g. `Warn: Control failure: site Demand 14:00-14:15 - battery discharging at 40W vs 1800W
expected (load - PV)`. `failing()` covers a Demand period still failing, which keeps the GE Cloud re-read follow-up
working.

## Constraints

- `control_monitor.py` stays free of engine dependencies; the Demand window logic lives there, fed numbers by
  `execute.py`.
- Unit tests for every new path (window integration, each verdict, exclusions, restore of a `"site"` event).
- Docs: `docs/output-data.md` control failure section and the Metrics view note in `docs/web-interface.md`.

## Left to the builder

- Exact SoC margins for "near reserve" and "near full", and the minimum reading count.
- Whether the window integration lives in `ControlMonitor` or a small helper class it owns.
