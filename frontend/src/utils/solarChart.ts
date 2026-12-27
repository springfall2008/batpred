import type { ChartPoint } from './batteryChart'
import { planDateKey, planMidnight } from './planTime'

export type SolarChartWindow = {
  start: number
  end: number
}

export type SolarPowerWindow = SolarChartWindow & {
  forecastDays: number
}

/** Show today alone, or a calendar range that includes history, today and tomorrow. */
export function getSolarChartWindow(generatedAt: string, days: number, timezone?: string): SolarChartWindow {
  return { start: planMidnight(generatedAt, timezone, -Math.max(0, days - 1)), end: planMidnight(generatedAt, timezone, 1) }
}

/** Show today so far and the next 24 hours, or available forecast days with the rest of the range filled by history. */
export function getSolarPowerWindow(generatedAt: string, days: number, forecastEnd: number, timezone?: string): SolarPowerWindow {
  const now = Date.parse(generatedAt)
  const forecastDays = Number.isFinite(forecastEnd) && forecastEnd >= now
    ? Math.min(days, Math.round((Date.parse(planDateKey(forecastEnd, timezone)) - Date.parse(planDateKey(now, timezone))) / 86400000) + 1)
    : 0

  if (days === 1) {
    return { start: planMidnight(now, timezone), end: now + 24 * 60 * 60 * 1000, forecastDays }
  }

  const futureDays = Math.max(1, forecastDays)

  return { start: planMidnight(now, timezone, futureDays - days), end: planMidnight(now, timezone, futureDays), forecastDays }
}

/** Join the forecast recorded in the past to the current forecast from now onwards. */
export function combineSolarForecast(history: ChartPoint[], current: ChartPoint[], now: number): ChartPoint[] {
  return [
    ...history.filter((point) => point.x <= now),
    ...current.filter((point) => point.x > now)
  ].sort((left, right) => left.x - right.x)
}

/** Return the highest power reading, or null when the selected range is empty. */
export function peakSolarPower(points: ChartPoint[]): number | null {
  return points.length ? Math.max(...points.map((point) => point.y)) : null
}

/** Sum the final cumulative energy reached on each calendar day in the plan's zone. */
export function sumDailyCumulative(points: ChartPoint[], timezone?: string): number | null {
  if (!points.length) return null

  const dailyTotals = new Map<string, number>()
  points.forEach((point) => {
    const day = planDateKey(point.x, timezone)
    dailyTotals.set(day, Math.max(dailyTotals.get(day) ?? 0, point.y))
  })

  return Array.from(dailyTotals.values()).reduce((total, value) => total + value, 0)
}

/** Compare cumulative generation with the forecast energy expected in the same period. */
export function solarAccuracy(actual: number | null, forecast: number | null) {
  if (actual === null || forecast === null) {
    return { difference: null, achieved: null }
  }

  return {
    difference: actual - forecast,
    achieved: forecast > 0 ? actual / forecast * 100 : null
  }
}
