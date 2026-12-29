import type { TimestampRangeSeries } from '../types/charts'
import type { ChartPoint } from './batteryChart'

/** A rate with the low and high forecast around it. */
export type RatePoint = ChartPoint & { rate: number; low: number; high: number }

/** Add the forecast range to each rate. A rate without one is its own low and high, so shading closes up there and does not bridge the gap. */
export function withRange(points: ChartPoint[], series: TimestampRangeSeries): RatePoint[] {
  const ranges = new Map(Object.entries(series).map(([timestamp, range]) => [Date.parse(timestamp), range]))
  return points.map((point) => {
    const [low, high] = ranges.get(point.x) ?? [point.y, point.y]
    return { ...point, rate: point.y, low, high }
  })
}

export const hasRange = (points: RatePoint[]) => points.some(({ low, high }) => high > low)

/** Return the latest tariff value active at a given time. */
export function currentRate(points: ChartPoint[], at: number): number | null {
  return points.reduce<number | null>((latest, point) => point.x <= at ? point.y : latest, null)
}

/** Summarise future import and export opportunities in the selected chart range. */
export function upcomingRateExtremes(
  importPoints: ChartPoint[],
  exportPoints: ChartPoint[],
  start: number,
  end: number
) {
  const upcomingImports = importPoints.filter((point) => point.x >= start && point.x <= end)
  const upcomingExports = exportPoints.filter((point) => point.x >= start && point.x <= end)

  return {
    lowestImport: upcomingImports.length
      ? Math.min(...upcomingImports.map((point) => point.y))
      : null,
    highestExport: upcomingExports.length
      ? Math.max(...upcomingExports.map((point) => point.y))
      : null
  }
}
