# -----------------------------------------------------------------------------
# Predbat Home Battery System
# Copyright Trefor Southwell 2026 - All Rights Reserved
# This application maybe used for personal use only and not for commercial use
# -----------------------------------------------------------------------------

"""Shared photovoltaic conversion model.

Converts Open-Meteo global tilted irradiance (GTI) into PV energy, applying a
SAPM/PVWatts cell-temperature derate to each hourly sample, which covers the
preceding hour.
Shared by the live Solcast/Open-Meteo forecast path and the annual prediction
tool so the two cannot drift apart.
"""

import math
from datetime import datetime, timedelta

import pytz

from utils import dp4

# PVWatts / SAPM cell temperature model constants (glass/glass, open rack)
# Equivalent to pvlib.temperature.sapm_cell with open_rack_glass_glass parameters
_SAPM_A = -3.47
_SAPM_B = -0.0594
_SAPM_DELTA_T = 3.0

# c-Si temperature coefficient: -0.4%/degC relative to STC (25degC)
_TEMP_COEFF = 0.004
_STC_TEMP_C = 25.0

# Defaults used when a sample has no measured value
_DEFAULT_TEMP_C = 25.0
_DEFAULT_WIND_MS = 1.0

# Applied when no ensemble P10 data is available
_DEFAULT_P10_FALLBACK = 0.7
_DEFAULT_P90_FALLBACK = 1.3


def pvwatts_cell_temperature(poa_global, temp_air, wind_speed):
    """Compute PV cell temperature using the SAPM (PVWatts) model.

    Parameters correspond to a glass/glass module on an open rack (the most
    common residential case). Formula: T_cell = T_air + GTI*exp(a + b*wind) + (GTI/1000)*deltaT
    """
    return temp_air + poa_global * math.exp(_SAPM_A + _SAPM_B * wind_speed) + (poa_global / 1000.0) * _SAPM_DELTA_T


def convert_azimuth(az):
    """
    Convert azimuth from Predbat/Solcast convention to Forecast.solar/Open-Meteo convention.
    Predbat/Solcast convention:         0 = North, -90 = East, 90 = West, 180 = South
    Forecast.solar/Open-Meteo convention: 0 = South, -90 = East, 90 = West, +/-180 = North
    """
    if az >= 0:
        az = 180 - az
    else:
        az = -180 - az

    return az


def merge_open_meteo_models(hourly, keys):
    """Average per-model Open-Meteo columns into the bare key.

    When several models are requested (``models=a,b,c``), Open-Meteo returns one column per model
    with the model name as a suffix (e.g. ``global_tilted_irradiance_ecmwf_ifs025``) and no bare
    column. Each bare key that is missing is filled with the hour-by-hour mean of its suffixed
    columns, ignoring models with no value for that hour (models have different horizons). A bare
    key already present (one model, or none requested) is left untouched.
    """
    merged = dict(hourly)
    for key in keys:
        if key in hourly:
            continue
        columns = [values for name, values in hourly.items() if name.startswith(key + "_") and isinstance(values, list)]
        if not columns:
            continue
        averaged = []
        for idx in range(max(len(column) for column in columns)):
            values = [column[idx] for column in columns if idx < len(column) and column[idx] is not None]
            averaged.append(sum(values) / len(values) if values else None)
        merged[key] = averaged
    return merged


def _temperature_efficiency(gti, temp, wind):
    """Return the cell-temperature efficiency multiplier for one irradiance sample."""
    t_cell = pvwatts_cell_temperature(gti, temp, wind)
    # No lower clamp on (t_cell - 25): cool cells genuinely produce more power.
    # Cap at 1.1 (10% above STC) to prevent unrealistic gains at very cold temperatures.
    return max(0.5, min(1.1, 1.0 - _TEMP_COEFF * (t_cell - _STC_TEMP_C)))


def gti_hourly_to_period_kwh(times, gti_values, temp_values, wind_values, kwp, system_loss, shading_factors=None, band_ratio=None, p10_fallback=_DEFAULT_P10_FALLBACK, p90_fallback=_DEFAULT_P90_FALLBACK):
    """Convert hourly GTI samples into per-hour PV energy for a single array.

    Open-Meteo's hourly radiation is the mean over the PRECEDING hour ("Solar radiation is averaged
    over the past hour"), so the sample stamped t is the energy of the hour from t - 1h to t, and is
    returned keyed by that hour's start. Reading it as an instant at t and averaging neighbouring
    samples, as this function used to, placed the forecast half an hour late. Temperature and wind
    are instants, so the hour is derated with the average of the values at its two ends (or the
    value at t alone when the previous sample is missing); band_ratio entries are keyed by the same
    sample timestamps, so a ratio follows its sample.

    Args:
        times: list of ISO timestamp strings, "%Y-%m-%dT%H:%M", assumed UTC
        gti_values: list of global tilted irradiance values in W/m2 (preceding-hour means), aligned to times
        temp_values: list of air temperatures in degC, aligned to times
        wind_values: list of wind speeds in m/s, aligned to times
        kwp: array peak power in kW
        system_loss: fractional system loss, e.g. 0.05 for 95% efficiency
        shading_factors: optional list of 12 per-month multipliers, by the month the hour starts in
        band_ratio: optional dict of timestamp string to (p10_ratio, p90_ratio), each relative to P50
        p10_fallback: multiplier applied to P50 when band_ratio has no entry
        p90_fallback: multiplier applied to P50 when band_ratio is given but has no entry

    Returns:
        dict of tz-aware UTC hour-start datetime to {"pv_estimate": kWh, "pv_estimate10": kWh},
        plus "pv_estimate90": kWh when band_ratio is given
    """
    period_data = {}
    prev_stamp = prev_temp = prev_wind = None
    for idx, ts in enumerate(times):
        if idx >= len(gti_values):
            break
        try:
            stamp = datetime.strptime(ts, "%Y-%m-%dT%H:%M")
            stamp = stamp.replace(tzinfo=pytz.utc)
        except (ValueError, TypeError):
            continue
        gti = gti_values[idx]
        if gti is None:
            gti = 0.0
        temp = temp_values[idx] if idx < len(temp_values) and temp_values[idx] is not None else _DEFAULT_TEMP_C
        wind = wind_values[idx] if idx < len(wind_values) and wind_values[idx] is not None else _DEFAULT_WIND_MS
        temp_now, wind_now = temp, wind
        if prev_stamp is not None and stamp - prev_stamp == timedelta(hours=1):
            # Temperature and wind are instants, so the hour the irradiance covers is the average of its two ends
            temp = 0.5 * (prev_temp + temp)
            wind = 0.5 * (prev_wind + wind)
        prev_stamp, prev_temp, prev_wind = stamp, temp_now, wind_now
        eta_temp = _temperature_efficiency(gti, temp, wind)
        # A mean power over one hour is that hour's energy in kWh
        pv50 = dp4((gti / 1000.0) * kwp * eta_temp * (1.0 - system_loss))
        # The ratios scale the already derated P50, held to the side of it they belong on
        p10_ratio, p90_ratio = band_ratio.get(ts, (p10_fallback, p90_fallback)) if band_ratio else (p10_fallback, p90_fallback)
        pv10 = dp4(pv50 * min(max(p10_ratio, 0.0), 1.0))
        pv90 = dp4(pv50 * max(p90_ratio, 1.0))

        hour_start = stamp - timedelta(hours=1)
        if shading_factors and len(shading_factors) == 12:
            shading_month = shading_factors[hour_start.month - 1]
            pv50 = dp4(pv50 * shading_month)
            pv10 = dp4(pv10 * shading_month)
            pv90 = dp4(pv90 * shading_month)

        period_data[hour_start] = {"pv_estimate": pv50, "pv_estimate10": pv10}
        if band_ratio is not None:
            period_data[hour_start]["pv_estimate90"] = pv90

    return period_data
