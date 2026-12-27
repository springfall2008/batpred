import type { PredheatChartData, PredheatSeries } from '../types/charts'
import { getChartWindow, type ChartPoint, type ChartWindow } from './batteryChart'

export type PredheatView = 'temperatures' | 'cost' | 'calibration-temperature' | 'calibration-energy'

export type PredheatLine = {
  key: string
  label: string
  colour: string
  forecast?: boolean
  stepped?: boolean
}

const indoor = '#3b82f6'
const outdoor = '#0d9488'
const target = '#d97706'
const volume = '#8b5cf6'
const energy = '#dc2626'

export const predheatLines: Record<PredheatView, PredheatLine[]> = {
  temperatures: [
    { key: 'internal_actual', label: 'Indoor temperature', colour: indoor },
    { key: 'internal_forecast', label: 'Indoor forecast', colour: indoor, forecast: true },
    { key: 'external_actual', label: 'Outdoor temperature', colour: outdoor },
    { key: 'external_forecast', label: 'Outdoor forecast', colour: outdoor, forecast: true },
    { key: 'target_actual', label: 'Target temperature', colour: target, stepped: true },
    { key: 'target', label: 'Target forecast', colour: target, forecast: true, stepped: true },
    { key: 'heat_to', label: 'Heating target', colour: '#db2777', forecast: true, stepped: true },
    { key: 'volume_actual', label: 'Volume temperature', colour: volume },
    { key: 'volume_forecast', label: 'Volume forecast', colour: volume, forecast: true },
    { key: 'energy_actual', label: 'Heating energy', colour: energy },
    { key: 'energy_forecast', label: 'Energy forecast', colour: energy, forecast: true }
  ],
  cost: [
    { key: 'cost_actual', label: 'Cost so far today', colour: indoor },
    { key: 'cost_forecast', label: 'Predicted cost', colour: energy, forecast: true }
  ],
  'calibration-temperature': [
    { key: 'internal_actual', label: 'Indoor temperature', colour: indoor },
    { key: 'internal_h1', label: 'Predicted 1h ahead', colour: '#ea580c', forecast: true },
    { key: 'internal_h2', label: 'Predicted 2h ahead', colour: '#db2777', forecast: true },
    { key: 'internal_h8', label: 'Predicted 8h ahead', colour: '#7c3aed', forecast: true },
    { key: 'external_actual', label: 'Outdoor temperature', colour: outdoor },
    { key: 'target_actual', label: 'Target temperature', colour: target, stepped: true },
    { key: 'volume_actual', label: 'Volume temperature', colour: '#6b7280' }
  ],
  'calibration-energy': [
    { key: 'energy_actual', label: 'Heating energy', colour: energy },
    { key: 'energy_h1', label: 'Predicted 1h ahead', colour: '#ea580c', forecast: true },
    { key: 'energy_h8', label: 'Predicted 8h ahead', colour: '#7c3aed', forecast: true }
  ]
}

/** Sorted chart points, with NaN for a null value so the line breaks there instead of dropping to zero. */
export function gappedPoints(series: PredheatSeries | undefined): ChartPoint[] {
  return Object.entries(series ?? {})
    .map(([timestamp, value]) => ({ x: Date.parse(timestamp), y: value === null ? NaN : Number(value) }))
    .filter((point) => Number.isFinite(point.x))
    .sort((left, right) => left.x - right.x)
}

/** The times to show: around now for temperatures, today and the forecast for cost, and all there is for calibration. */
export function predheatWindow(data: PredheatChartData, hours: number, timezone?: string): ChartWindow {
  const around = getChartWindow(data.generated_at, hours, timezone)
  if (data.chart === 'predheat') return around

  const now = Date.parse(data.generated_at)
  const times = Object.values(data.series).flatMap((series) => Object.keys(series).map((timestamp) => Date.parse(timestamp))).filter(Number.isFinite)
  return {
    start: times.reduce((first, time) => Math.min(first, time), now),
    end: data.chart === 'predheat_cost' ? around.end : times.reduce((last, time) => Math.max(last, time), now)
  }
}
