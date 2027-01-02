import { useEffect, useState } from 'react'

import type { WeatherForecast } from '../utils/overview'

const FORECAST_REFRESH_MS = 15 * 60 * 1000

// Kept across page visits, so returning to one shows the last forecast straight away
let lastForecast: WeatherForecast | null = null

/** The weather forecast behind the Overview's Detailed weather forecast option, refreshed every quarter of an hour. */
export function useWeatherForecast(enabled: boolean): WeatherForecast | null {
  const [forecast, setForecast] = useState<WeatherForecast | null>(lastForecast)
  useEffect(() => {
    if (!enabled) return
    let active = true
    const load = () => {
      fetch('../api/weather_forecast', { cache: 'no-store' })
        .then((response) => response.ok ? response.json() : null)
        .then((data: WeatherForecast | null) => { if (active && data) { lastForecast = data; setForecast(data) } })
        .catch(() => {})
    }
    load()
    const timer = window.setInterval(load, FORECAST_REFRESH_MS)
    return () => { active = false; window.clearInterval(timer) }
  }, [enabled])
  return enabled ? forecast : null
}
