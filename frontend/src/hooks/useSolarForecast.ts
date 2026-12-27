import { useEffect, useState } from 'react'

import type { SolarForecastData } from '../types/solarForecast'
import { pollWhileVisible } from '../utils/polling'

/** Predbat's solar forecast by day, refreshed every minute. error says the last refresh failed; data is then the previous answer. */
export function useSolarForecast() {
  const [data, setData] = useState<SolarForecastData | null>(null)
  const [error, setError] = useState(false)

  useEffect(() => {
    let active = true
    const refresh = () => {
      fetch('../api/solar_forecast', { cache: 'no-store' })
        .then((response) => {
          if (!response.ok) throw new Error(`HTTP ${response.status}`)
          return response.json() as Promise<SolarForecastData>
        })
        .then((result) => { if (active) { setData(result); setError(false) } })
        .catch(() => { if (active) setError(true) })
    }
    refresh()
    const stopPolling = pollWhileVisible(refresh, 60_000)
    return () => {
      active = false
      stopPolling()
    }
  }, [])

  return { data, error }
}
