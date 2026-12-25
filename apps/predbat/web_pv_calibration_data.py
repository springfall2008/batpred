"""PV calibration status and evidence, for the PV Calibration page of both web interfaces."""

import math
from collections import Counter
from datetime import datetime, timedelta

from const import PV_CALIBRATION_HALF_LIFE_DAYS, PV_CALIBRATION_HISTORY_DAYS, PV_CALIBRATION_MIN_DAYS, PV_CALIBRATION_MIN_SLOT_POINTS


def next_scan_time(solar, local_tz, now_utc):
    """
    When the history is next scanned: the daily scan, or the one just after local midnight that adds yesterday, whichever comes
    first (only while that midnight is still ahead: after a failed scan the last success can be days old, and the retry is next).
    """
    next_scan = solar.pv_calibration_next_scan
    if next_scan and solar.pv_calibration_last_success:
        last_local = solar.pv_calibration_last_success.astimezone(local_tz)
        # localize() rather than replace() + normalize(): across a clock change normalize keeps the instant and lands on 23:00 or 01:00
        next_midnight = local_tz.localize(datetime.combine(last_local.date() + timedelta(days=1), datetime.min.time()))
        if next_midnight > now_utc:
            next_scan = min(next_scan, next_midnight)
    return next_scan


def status_rows(solar, state, reason, local_tz, now_utc):
    """The status table as (label, value) pairs of text."""
    model = solar.pv_calibration_model
    evidence = solar.pv_calibration_evidence or {}
    settings = solar.pv_calibration_settings_used or {}
    overridden = settings.get("overridden") or set()

    def when(stamp):
        """A datetime in local time as YYYY-MM-DD HH:MM, or blank."""
        if not stamp:
            return ""
        return stamp.astimezone(local_tz).strftime("%Y-%m-%d %H:%M")

    def setting(key, fmt):
        """A setting formatted, marked when apps.yaml sets it."""
        value = settings.get(key)
        if value is None:
            return ""
        return fmt.format(value) + (" (apps.yaml)" if key in overridden else "")

    rows = [
        ("Calibration", state),
        ("Reason", reason),
        ("Days stored", "{} ({} to {})".format(len(evidence), min(evidence), max(evidence)) if evidence else "0"),
        ("Valid days used", "{} ({} down days skipped)".format(len(model.get("days_used") or []), len(model.get("down_days") or [])) if model else ""),
        ("Day factor applied", "{:.2f}".format(model["total"]) if model else ""),
        ("Day factor unshrunk", "{:.2f} (days typically within \u00b1{:.0f}% of it)".format(model["raw_total"], 100 * (math.exp(model["spread_day"]) - 1)) if model else ""),
        ("Half-life", setting("half_life", "{} days")),
        ("Shrink (day / half-hour)", "{} / {}".format(setting("shrink", "{:.2f}"), setting("shrink_slot", "{:.2f}")) if settings else ""),
        ("Days kept / daily scan", "{} / {}".format(setting("history_days", "{}"), setting("scan_days", "{}")) if settings else ""),
        ("Band (worst / best day)", "{:.2f} / {:.2f}".format(solar.pv_calibration_worst_scaling, solar.pv_calibration_best_scaling)),
        (
            "Last scan",
            "{} - {}".format(when(solar.pv_calibration_last_scan), solar.pv_calibration_scan_status) if solar.pv_calibration_last_scan else solar.pv_calibration_scan_status,
        ),
        ("Next scan", when(next_scan_time(solar, local_tz, now_utc))),
    ]
    ceiling = solar.pv_clipping_ceiling_kw()
    if ceiling:
        clipped = sum(record.get("clipped_minutes", 0) for record in evidence.values())
        rows.append(("Clipping ceiling", "{:.2f} kW ({} minutes at the ceiling taken as the forecast)".format(ceiling, clipped)))
    return [(label, "" if value is None else str(value)) for label, value in rows]


def evidence_bands(model):
    """Two-hour bands: mean forecast and actual kWh per valid day, the factors at the band's middle slot, and the number of points."""
    valid_days = max(len(set(model.get("days_used") or [])), 1)
    minutes = sorted(model["adj"])
    slot_minutes = min((b - a for a, b in zip(minutes, minutes[1:])), default=30)
    bands = []
    for band_start in range(0, 24 * 60, 120):
        band = [point for point in model["slot_points"] if band_start <= point["minute"] < band_start + 120]
        forecast = sum(point["forecast_kwh"] for point in band) / valid_days
        actual = sum(point["actual_kwh"] for point in band) / valid_days
        if forecast < 0.01 and actual < 0.01:
            continue
        middle = band_start + 60 - (60 % slot_minutes)
        bands.append(
            {
                "time": "{:02d}:00-{:02d}:00".format(band_start // 60, (band_start + 120) // 60),
                "forecast_kwh": round(forecast, 4),
                "actual_kwh": round(actual, 4),
                "unshrunk": round(model["raw_adj"].get(middle, model["raw_total"]), 4),
                "applied": round(model["adj"].get(middle, model["total"]), 4),
                "points": len(band),
            }
        )
    return bands


def pv_calibration_chart_data(base, prefix, local_tz, now_utc):
    """
    Everything the PV Calibration page shows. "slots", "days" and "bands" are None until there is a model to draw, and then "message"
    says why; without the solar component there are no status rows either.
    """
    result = {"chart": "pv_calibration", "ready": True, "state": None, "rows": [], "description": "", "message": None, "slots": None, "days": None, "bands": None}
    components = getattr(base, "components", None)
    solar = components.get_component("solar") if components else None
    if solar is None:
        result["message"] = "Solar forecast component is not running, so there is no PV calibration to show."
        return result

    # Always a solcast.SolarAPI, whose initialize() sets all of these; evidence and settings are None until it first runs
    model = solar.pv_calibration_model
    settings = solar.pv_calibration_settings_used or {}
    if not base.get_arg("metric_pv_calibration_enable", True):
        state, reason = "Off", "switch.{}_metric_pv_calibration_enable is off: the raw forecast is used".format(prefix)
    elif model is None:
        state, reason = "Waiting", "not enough evidence yet: calibration needs {} valid days".format(PV_CALIBRATION_MIN_DAYS)
    else:
        state, reason = "On", ""
    result["state"] = state
    result["rows"] = status_rows(solar, state, reason, local_tz, now_utc)
    result["description"] = (
        "Predbat compares each half hour of your actual solar generation with the forecast your provider gave for it, over the last {} days, and calibrates the forecast "
        "with a day factor and a half-hour shape. Recent days count for more (a day's weight halves every {} days). Each factor only moves as far as the evidence supports: "
        "when the days scatter either side of the forecast with no consistent direction it stays close to 1, and a consistent difference is corrected. "
        "The charts show every stored day as a dot - larger for more forecast energy, fainter for older days - against the factor worked out from them before (unshrunk) and after that limit (applied)."
    ).format(settings.get("history_days", PV_CALIBRATION_HISTORY_DAYS), settings.get("half_life", PV_CALIBRATION_HALF_LIFE_DAYS))
    if model is None:
        result["message"] = "Not enough evidence to calibrate yet: the charts appear once there are {} valid days.".format(PV_CALIBRATION_MIN_DAYS)
        return result

    result["slots"] = {
        # Minute of the day, actual / forecast, forecast kWh, the day's weight
        "points": [[point["minute"], round(point["ratio"], 4), round(point["forecast_kwh"], 4), round(point["weight"], 4)] for point in model["slot_points"]],
        "raw_adj": {str(minute): round(value, 4) for minute, value in model["raw_adj"].items()},
        "adj": {str(minute): round(value, 4) for minute, value in model["adj"].items()},
        # Slots with their own evidence: elsewhere the factor is just the day factor, so the lines are not drawn there
        "evidence_minutes": sorted(minute for minute, count in Counter(point["minute"] for point in model["slot_points"]).items() if count >= PV_CALIBRATION_MIN_SLOT_POINTS),
    }
    result["days"] = {
        # Day, actual / forecast (None when nothing was forecast), forecast kWh, whether it was a down day
        "points": [[point["day"], round(point["ratio"], 4) if point["ratio"] is not None else None, round(point["forecast_kwh"], 3), bool(point["down"])] for point in model["day_points"]],
        "raw_total": round(model["raw_total"], 4),
        "total": round(model["total"], 4),
    }
    result["bands"] = evidence_bands(model)
    return result
