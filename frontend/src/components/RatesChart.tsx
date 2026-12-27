import { useThemeRevision } from '../hooks/useThemeRevision'
import { useEffect, useMemo, useRef, useState } from 'react'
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

import type { RatesChartData, RatesChartSeries } from '../types/charts'
import { chartPlanOverlay } from '../utils/chartPlanOverlay'
import { roundTimeTicks } from '../utils/chartTicks'
import { formatChartTimestamp } from '../utils/chartZoom'
import type { Plan } from '../types/plan'
import { useStoredState } from '../hooks/useStoredState'
import {
  actionAtTime,
  formatPlanAction,
  getChartWindow,
  steppedPointsInWindow,
  toChartPoints,
  type ChartPoint
} from '../utils/batteryChart'
import { formatRate } from '../utils/currency'
import { currentRate, hasRange, upcomingRateExtremes, withRange, type RatePoint } from '../utils/ratesChart'

import './BatteryChart.css'

Chart.register(LineController, LineElement, PointElement, LinearScale, Filler, Tooltip, Legend)

type RatesChartProps = {
  data: RatesChartData
  plan: Plan
}

type ComparisonKey = 'gas' | 'actual_hourly' | 'actual_today'

type RateLegendItem = {
  key: keyof RatesChartSeries
  label: string
  colour: string
  description?: string
  dashed?: boolean
}

const primaryLegendItems: RateLegendItem[] = [
  { key: 'import', label: 'Import rate', colour: 'var(--color-current)' },
  { key: 'export', label: 'Export rate', colour: 'var(--color-export)' }
]

const rangeLegendItems: RateLegendItem[] = [
  { key: 'import_range', label: 'Import forecast range', colour: 'color-mix(in srgb, var(--color-current) 24%, transparent)' },
  { key: 'export_range', label: 'Export forecast range', colour: 'color-mix(in srgb, var(--color-export) 24%, transparent)' }
]

const comparisonOptions: Array<RateLegendItem & { key: ComparisonKey }> = [
  {
    key: 'gas',
    label: 'Gas rate',
    colour: '#d97706',
    dashed: true,
    description: 'Forecast gas tariff supplied to Predbat.'
  },
  {
    key: 'actual_hourly',
    label: 'Hourly average cost',
    colour: '#0891b2',
    dashed: true,
    description: 'Measured average electricity cost per kWh for each recent hour.'
  },
  {
    key: 'actual_today',
    label: 'Daily average cost',
    colour: '#64748b',
    dashed: true,
    description: 'Running average electricity cost per kWh for today.'
  }
]

function RateLegend({ item, square = false }: { item: RateLegendItem; square?: boolean }) {
  return (
    <span className={`battery-chart-legend-item power-chart-legend-item ${square ? 'is-square' : ''} ${item.dashed ? 'is-hollow' : ''}`}>
      <span
        className="battery-chart-legend-marker"
        style={{ '--battery-chart-legend-colour': item.colour } as React.CSSProperties}
        aria-hidden="true"
      />
      <span>{item.label}</span>
    </span>
  )
}

function formatRateValue(value: number | null, currencyUnit: string): string {
  return value === null ? '—' : formatRate(value, currencyUnit)
}

/** Render forecast import/export tariffs and optional measured average rates. */
export default function RatesChart({ data, plan }: RatesChartProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [forecastHours, setForecastHours] = useStoredState<number>('predbat-chart-rates-range', 24, [12, 24, 48])
  const [comparisons, setComparisons] = useState<Set<ComparisonKey>>(new Set())
  const themeRevision = useThemeRevision()
  const generatedAt = Date.parse(data.generated_at)
  const window = useMemo(
    () => getChartWindow(data.generated_at, forecastHours, plan.timezone),
    [data.generated_at, forecastHours, plan.timezone]
  )
  const importPoints = useMemo(
    () => steppedPointsInWindow(withRange(toChartPoints(data.series.import), data.series.import_range), window),
    [data.series.import, data.series.import_range, window]
  )
  const exportPoints = useMemo(
    () => steppedPointsInWindow(withRange(toChartPoints(data.series.export), data.series.export_range), window),
    [data.series.export, data.series.export_range, window]
  )
  const currentImport = currentRate(importPoints, generatedAt)
  const currentExport = currentRate(exportPoints, generatedAt)
  const extremes = upcomingRateExtremes(importPoints, exportPoints, generatedAt, window.end)
  const comparisonPoints = useMemo<Record<ComparisonKey, ChartPoint[]>>(() => ({
    gas: steppedPointsInWindow(toChartPoints(data.series.gas), window),
    actual_hourly: steppedPointsInWindow(toChartPoints(data.series.actual_hourly), window),
    actual_today: steppedPointsInWindow(toChartPoints(data.series.actual_today), window)
  }), [data.series, window])


  useEffect(() => {
    if (!canvasRef.current) {
      return
    }

    const styles = getComputedStyle(document.documentElement)
    const textColour = styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563'
    const gridColour = styles.getPropertyValue('--color-border').trim() || '#e5e7eb'
    const importColour = styles.getPropertyValue('--color-current').trim() || '#3b82f6'
    const exportColour = styles.getPropertyValue('--color-export').trim() || '#7c3aed'
    const nowColour = styles.getPropertyValue('--color-warning').trim() || '#f59e0b'

    const datasets: ChartDataset<'line', ChartPoint[]>[] = [
      {
        label: 'Import rate',
        data: importPoints,
        borderColor: importColour,
        backgroundColor: importColour,
        borderWidth: 3,
        pointRadius: importPoints.length === 1 ? 3 : 0,
        stepped: true
      },
      {
        label: 'Export rate',
        data: exportPoints,
        borderColor: exportColour,
        backgroundColor: exportColour,
        borderWidth: 3,
        pointRadius: exportPoints.length === 1 ? 3 : 0,
        stepped: true
      }
    ]

    comparisonOptions.forEach(({ key, label, colour }) => {
      if (!comparisons.has(key) || !comparisonPoints[key].length) {
        return
      }

      datasets.push({
        label,
        data: comparisonPoints[key],
        borderColor: colour,
        backgroundColor: colour,
        borderWidth: 1.5,
        borderDash: [5, 5],
        pointRadius: 0,
        stepped: true
      })
    })

    // Added last so they are drawn behind every line. The low and high take their rate's label, for one shared tooltip line
    for (const [label, points, colour] of [['Import rate', importPoints, importColour], ['Export rate', exportPoints, exportColour]] as const) {
      if (!hasRange(points)) continue
      const shade = `${colour}26`
      const edge = { label, borderColor: colour, backgroundColor: colour, borderWidth: 0, pointRadius: 0, pointHoverRadius: 0, stepped: true }
      datasets.push(
        { ...edge, data: points.map((point) => ({ ...point, y: point.low })) },
        { ...edge, data: points.map((point) => ({ ...point, y: point.high })), fill: { target: '-1', above: shade, below: shade } }
      )
    }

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
                return `${value}${data.currency_unit}`
              }
            }
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            filter: (item, index, items) => items.findIndex(({ dataset }) => dataset.label === item.dataset.label) === index,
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
                const { rate, low, high } = item.raw as Partial<RatePoint>
                const format = (value: number) => formatRate(value, data.currency_unit)
                const value = `${item.dataset.label}: ${format(rate ?? Number(item.parsed.y))}`
                return low !== undefined && high !== undefined && high > low ? `${value} (${format(low)} - ${format(high)})` : value
              },
              footer(items) {
                const action = actionAtTime(plan.rows, Number(items[0]?.parsed.x))
                return action ? `Plan: ${formatPlanAction(action)}` : ''
              }
            }
          }
        }
      }
    }

    const chart = new Chart(canvasRef.current, configuration)
    return () => chart.destroy()
  }, [comparisonPoints, comparisons, data, exportPoints, generatedAt, importPoints, plan, themeRevision, window])

  function toggleComparison(key: ComparisonKey) {
    setComparisons((currentComparisons) => {
      const nextComparisons = new Set(currentComparisons)
      if (nextComparisons.has(key)) {
        nextComparisons.delete(key)
      } else {
        nextComparisons.add(key)
      }
      return nextComparisons
    })
  }

  return (
    <section className="battery-chart-card" aria-labelledby="rates-chart-heading">
      <div className="battery-chart-header">
        <div>
          <h2 id="rates-chart-heading">Rates</h2>
          <p>Import and export tariffs alongside Predbat's scheduled actions.</p>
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
        <div><span>Current import</span><strong>{formatRateValue(currentImport, data.currency_unit)}</strong></div>
        <div><span>Current export</span><strong>{formatRateValue(currentExport, data.currency_unit)}</strong></div>
        <div><span>Lowest upcoming import</span><strong>{formatRateValue(extremes.lowestImport, data.currency_unit)}</strong></div>
        <div><span>Highest upcoming export</span><strong>{formatRateValue(extremes.highestExport, data.currency_unit)}</strong></div>
      </div>

      <div className="battery-chart-legend" role="group" aria-label="Chart series">
        {primaryLegendItems.map((item) => <RateLegend item={item} key={item.key} />)}
        {rangeLegendItems
          .filter(({ key }) => hasRange(key === 'import_range' ? importPoints : exportPoints))
          .map((item) => <RateLegend square item={item} key={item.key} />)}
        {comparisonOptions
          .filter(({ key }) => comparisons.has(key) && comparisonPoints[key].length)
          .map((item) => <RateLegend item={item} key={item.key} />)}
      </div>

      <div className="battery-chart-canvas">
        <canvas ref={canvasRef} role="img" aria-label="Forecast import and export electricity rates" />
      </div>

      <details className="battery-chart-comparisons">
        <summary>Compare measured averages and gas</summary>
        <div>
          {comparisonOptions.map((item) => (
            <label
              className={comparisonPoints[item.key].length ? '' : 'is-unavailable'}
              key={item.key}
              title={comparisonPoints[item.key].length ? item.description : 'No data in this range'}
            >
              <input
                type="checkbox"
                checked={comparisons.has(item.key)}
                disabled={!comparisonPoints[item.key].length}
                onChange={() => toggleComparison(item.key)}
              />
              <span>{item.label}</span>
              {!comparisonPoints[item.key].length && <small>No data in this range</small>}
            </label>
          ))}
        </div>
      </details>

      <div className="battery-chart-band-key" role="group" aria-label="Plan action shading">
        <RateLegend
          square
          item={{ key: 'import', label: 'Charge period', colour: 'color-mix(in srgb, var(--color-charge) 24%, transparent)' }}
        />
        <RateLegend
          square
          item={{ key: 'export', label: 'Export period', colour: 'color-mix(in srgb, var(--color-export) 24%, transparent)' }}
        />
      </div>
    </section>
  )
}
