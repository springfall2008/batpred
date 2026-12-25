import type { PowerChartSeries, TimestampSeries } from '../types/charts'

export type PowerPoint = {
  x: number
  y: number
}

/** Convert cumulative kWh readings into the average kW used in each interval. */
export function cumulativeEnergyToPower(series: TimestampSeries): PowerPoint[] {
  const energyPoints = Object.entries(series)
    .map(([timestamp, value]) => ({ x: Date.parse(timestamp), y: Number(value) }))
    .filter((point) => Number.isFinite(point.x) && Number.isFinite(point.y))
    .sort((left, right) => left.x - right.x)

  return energyPoints.slice(1).map((point, index) => {
    const previous = energyPoints[index]
    const hours = (point.x - previous.x) / (60 * 60 * 1000)
    const energy = Math.max(0, point.y - previous.y)

    return {
      x: point.x,
      y: hours > 0 ? energy / hours : 0
    }
  })
}

/** Start at the first actual reading, or just before now so that a forecast-only chart still shows the Now marker. */
export function getPowerChartWindow(generatedAt: string, forecastHours: number, actual: PowerPoint[][] = []) {
  const now = Date.parse(generatedAt)
  return {
    start: actual.reduce((start, points) => Math.min(start, points[0]?.x ?? start), now - 30 * 60 * 1000),
    end: now + forecastHours * 60 * 60 * 1000
  }
}

/** The solar left after clipping, or nothing when the plan expects to clip none, as the two lines would be the same. */
export function clippedSolar(series: PowerChartSeries): TimestampSeries {
  const after = series.solar_after_clipping ?? {}
  return Object.entries(after).some(([timestamp, value]) => value !== series.solar[timestamp]) ? after : {}
}

/** Summarise a normalised grid series: negative import and positive export. */
export function gridPowerPeaks(points: PowerPoint[]) {
  if (!points.length) {
    return { import: null, export: null }
  }

  return {
    import: Math.abs(Math.min(0, ...points.map((point) => point.y))),
    export: Math.max(0, ...points.map((point) => point.y))
  }
}
