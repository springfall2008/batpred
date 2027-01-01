import { useThemeRevision } from '../hooks/useThemeRevision'
import { useEffect, useMemo, useRef } from 'react'
import {
  Chart,
  Filler,
  Legend,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  Tooltip,
  type ChartConfiguration,
  type ChartDataset
} from 'chart.js'

import type { PowerChartData } from '../types/charts'
import { chartPlanOverlay } from '../utils/chartPlanOverlay'
import { roundTimeTicks } from '../utils/chartTicks'
import { formatChartTimestamp } from '../utils/chartZoom'
import type { Plan } from '../types/plan'
import { useStoredState } from '../hooks/useStoredState'
import { formatPlanAction, heldPointsInWindow, pointsInWindow, toChartPoints, type ChartPoint } from '../utils/batteryChart'
import { clippedSolar, cumulativeEnergyToPower, getPowerChartWindow, gridPowerPeaks } from '../utils/powerChart'

import './BatteryChart.css'

Chart.register(LineController, LineElement, PointElement, LinearScale, Filler, Tooltip, Legend)

type PowerChartProps = {
  data: PowerChartData
  plan: Plan
}

type PowerSeriesKey = 'battery' | 'solar' | 'clipped' | 'grid' | 'load' | 'iboost'

type PowerLegendItem = {
  key: PowerSeriesKey
  label: string
  colour: string
}

const legendItems: PowerLegendItem[] = [
  {
    key: 'solar',
    label: 'Solar generation',
    colour: 'var(--color-flow-solar)'
  },
  {
    key: 'clipped',
    label: 'Solar after clipping',
    colour: '#c2410c'
  },
  {
    key: 'load',
    label: 'Home demand',
    colour: 'var(--color-flow-home)'
  },
  {
    key: 'battery',
    label: 'Battery power',
    colour: 'var(--color-flow-battery)'
  },
  {
    key: 'grid',
    label: 'Grid power',
    colour: 'var(--color-flow-grid)'
  },
  {
    key: 'iboost',
    label: 'iBoost heating',
    colour: 'var(--color-hold-iboost)'
  }
]

function PowerLegendItem({ item, square = false }: { item: PowerLegendItem; square?: boolean }) {
  return (
    <span className={`battery-chart-legend-item power-chart-legend-item ${square ? 'is-square' : ''}`}>
      <span
        className="battery-chart-legend-marker"
        style={{ '--battery-chart-legend-colour': item.colour } as React.CSSProperties}
        aria-hidden="true"
      />
      <span>{item.label}</span>
    </span>
  )
}

function formatPower(value: number | null): string {
  return value === null ? '—' : `${value.toFixed(2)} kW`
}

function maximum(points: ChartPoint[]): number | null {
  return points.length ? Math.max(...points.map((point) => point.y)) : null
}

function powerDirection(key: PowerSeriesKey, value: number): string {
  if (key === 'battery') {
    return value < 0 ? 'charging' : value > 0 ? 'discharging' : 'idle'
  }
  if (key === 'grid') {
    return value > 0 ? 'importing' : value < 0 ? 'exporting' : 'idle'
  }
  if (key === 'clipped') {
    return 'left after clipping'
  }
  if (key === 'solar') {
    return 'generating'
  }
  if (key === 'load') {
    return 'home demand'
  }
  return 'water heating'
}

/** Render today's actual power and Predbat's optimised forecast with explicit flow direction. */
export default function PowerChart({ data, plan }: PowerChartProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [forecastHours, setForecastHours] = useStoredState<number>('predbat-chart-power-range', 24, [12, 24, 48])
  const themeRevision = useThemeRevision()
  const generatedAt = Date.parse(data.generated_at)
  const actual = useMemo(() => ({
    battery: toChartPoints(data.actual?.battery ?? {}),
    solar: toChartPoints(data.actual?.solar ?? {}),
    grid: toChartPoints(data.actual?.grid ?? {}),
    load: toChartPoints(data.actual?.load ?? {})
  }), [data.actual])
  const hasActual = Object.values(actual).some((series) => series.length > 0)
  const window = useMemo(
    () => getPowerChartWindow(data.generated_at, forecastHours, Object.values(actual)),
    [data.generated_at, forecastHours, actual]
  )

  const points = useMemo(() => ({
    battery: heldPointsInWindow(toChartPoints(data.series.battery), window),
    solar: heldPointsInWindow(toChartPoints(data.series.solar), window),
    clipped: heldPointsInWindow(toChartPoints(clippedSolar(data.series)), window),
    grid: heldPointsInWindow(toChartPoints(data.series.grid), window),
    load: heldPointsInWindow(toChartPoints(data.series.load), window),
    // Not held: power worked out from energy is zero after the first point of a flat stretch, not equal to it
    iboost: pointsInWindow(cumulativeEnergyToPower(data.series.iboost_energy), window)
  }), [data.series, window])
  const visibleItems = useMemo(() => legendItems.filter((item) => (item.key !== 'iboost' || points.iboost.some((point) => point.y > 0)) && (item.key !== 'clipped' || points.clipped.length > 0)), [points])
  const gridPeaks = gridPowerPeaks(points.grid)

  useEffect(() => {
    if (!canvasRef.current) {
      return
    }

    const styles = getComputedStyle(document.documentElement)
    const colours: Record<PowerSeriesKey, string> = {
      solar: styles.getPropertyValue('--color-flow-solar').trim() || '#f59e0b',
      clipped: '#c2410c',
      load: styles.getPropertyValue('--color-flow-home').trim() || '#16a34a',
      battery: styles.getPropertyValue('--color-flow-battery').trim() || '#2563eb',
      grid: styles.getPropertyValue('--color-flow-grid').trim() || '#6b7280',
      iboost: styles.getPropertyValue('--color-hold-iboost').trim() || '#0284c7'
    }
    const textColour = styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563'
    const gridColour = styles.getPropertyValue('--color-border').trim() || '#e5e7eb'
    const nowColour = styles.getPropertyValue('--color-warning').trim() || '#f59e0b'

    // Each actual line leads into its forecast in the same colour; the shading before now tells them apart
    const lines = visibleItems.flatMap((item) => {
      const measured = item.key === 'clipped' || item.key === 'iboost' ? [] : actual[item.key]
      const forecast = { item, label: hasActual ? `${item.label} forecast` : item.label, data: points[item.key] }
      return measured.length ? [{ item, label: item.label, data: measured }, forecast] : [forecast]
    })
    const datasets: ChartDataset<'line', ChartPoint[]>[] = lines.map(({ item, label, data }) => ({
      label,
      data: item.key === 'grid' ? data.map((point) => ({ ...point, y: -point.y })) : data,
      borderColor: colours[item.key],
      backgroundColor: colours[item.key],
      borderWidth: item.key === 'solar' || item.key === 'load' ? 3 : 2,
      pointRadius: 0,
      cubicInterpolationMode: 'monotone'
    }))

    const configuration: ChartConfiguration<'line', ChartPoint[]> = {
      type: 'line',
      data: { datasets },
      plugins: chartPlanOverlay(plan, { ...window, now: generatedAt, nowColour, zeroColour: textColour }),
      options: {
        animation: false,
        responsive: true,
        maintainAspectRatio: false,
        parsing: false,
        normalized: true,
        interaction: { intersect: false, mode: 'nearest' },
        scales: {
          x: {
            type: 'linear',
            afterBuildTicks: roundTimeTicks(plan.timezone),
            min: window.start,
            max: window.end,
            grid: { color: gridColour },
            ticks: {
              color: textColour,
              maxTicksLimit: 9,
              callback(value) {
                return formatChartTimestamp(value, {
                  weekday: 'short',
                  hour: '2-digit',
                  minute: '2-digit'
                }, plan.timezone)
              }
            }
          },
          y: {
            grid: { color: gridColour },
            ticks: {
              color: textColour,
              callback(value) {
                return `${value} kW`
              }
            }
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              title(items) {
                return formatChartTimestamp(items[0]?.parsed.x, {
                  weekday: 'short',
                  day: 'numeric',
                  month: 'short',
                  hour: '2-digit',
                  minute: '2-digit'
                }, plan.timezone)
              },
              label(item) {
                const key = lines[item.datasetIndex]?.item.key ?? 'load'
                const value = Number(item.parsed.y)
                return `${item.dataset.label}: ${Math.abs(value).toFixed(2)} kW · ${powerDirection(key, value)}`
              },
              footer(items) {
                const timestamp = Number(items[0]?.parsed.x)
                const row = [...plan.rows].reverse().find((candidate) => Date.parse(candidate.time) <= timestamp)
                return row ? `Plan: ${formatPlanAction(row.state)}` : ''
              }
            }
          }
        }
      }
    }

    const chart = new Chart(canvasRef.current, configuration)
    return () => chart.destroy()
  }, [actual, generatedAt, hasActual, plan, points, themeRevision, visibleItems, window])

  return (
    <section className="battery-chart-card" aria-labelledby="power-chart-heading">
      <div className="battery-chart-header">
        <div>
          <h2 id="power-chart-heading">Power</h2>
          <p>{hasActual ? "Actual power since midnight, then Predbat's optimised forecast." : "Predbat's optimised forecast for generation, demand and energy flow."}</p>
        </div>

        <div className="battery-chart-range" role="group" aria-label="Forecast range">
          {[12, 24, 48].map((hours) => (
            <button
              type="button"
              className={forecastHours === hours ? 'is-active' : ''}
              aria-pressed={forecastHours === hours}
              onClick={() => setForecastHours(hours)}
              key={hours}
            >
              {hours}h
            </button>
          ))}
        </div>
      </div>

      <div className="battery-chart-summary">
        <div><span>Peak solar</span><strong>{formatPower(maximum(points.solar))}</strong><small>Forecast</small></div>
        <div><span>Peak home demand</span><strong>{formatPower(maximum(points.load))}</strong><small>Forecast</small></div>
        <div><span>Peak grid import</span><strong>{formatPower(gridPeaks.import)}</strong><small>Forecast</small></div>
        <div><span>Peak grid export</span><strong>{formatPower(gridPeaks.export)}</strong><small>Forecast</small></div>
      </div>

      <div className="battery-chart-legend" role="group" aria-label="Chart series">
        {visibleItems.map((item) => <PowerLegendItem item={item} key={item.key} />)}
      </div>

      <div className="battery-chart-canvas">
        <canvas ref={canvasRef} role="img" aria-label={`${hasActual ? 'Actual and predicted' : 'Predicted'} solar, home, battery and grid power`} />
      </div>

      <div className="battery-chart-band-key" role="group" aria-label="Plan action shading">
        <PowerLegendItem
          square
          item={{
            key: 'battery',
            label: 'Charge period',
            colour: 'color-mix(in srgb, var(--color-charge) 24%, transparent)'
          }}
        />
        <PowerLegendItem
          square
          item={{
            key: 'grid',
            label: 'Export period',
            colour: 'color-mix(in srgb, var(--color-export) 24%, transparent)'
          }}
        />
      </div>
    </section>
  )
}
