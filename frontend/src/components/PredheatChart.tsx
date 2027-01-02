import { useThemeRevision } from '../hooks/useThemeRevision'
import { useEffect, useMemo, useRef } from 'react'
import { Chart, Legend, LinearScale, LineController, LineElement, PointElement, Tooltip } from 'chart.js'

import { useStoredState } from '../hooks/useStoredState'
import type { PredheatChartData } from '../types/charts'
import { pointsInWindow } from '../utils/batteryChart'
import { chartNowMarker } from '../utils/chartNowMarker'
import { roundTimeTicks } from '../utils/chartTicks'
import { formatChartTimestamp } from '../utils/chartZoom'
import { formatTwoDecimals } from '../utils/currency'
import { gappedPoints, predheatLines, predheatWindow, type PredheatView } from '../utils/predheatChart'

import './BatteryChart.css'

Chart.register(LineController, LineElement, PointElement, LinearScale, Tooltip, Legend)

const descriptions = {
  predheat: {
    heading: 'PredHeat temperatures',
    description: 'Temperatures and heating energy with PredHeat’s forecast and heating target. Dashed lines show predictions.',
    label: 'Indoor, outdoor and volume temperatures, heating energy, PredHeat forecasts and heating targets'
  },
  predheat_cost: {
    heading: 'PredHeat heating cost',
    description: 'The heating cost so far today and what PredHeat predicts. The dashed line shows the prediction.',
    label: 'Heating cost so far today and PredHeat’s predicted cost'
  },
  predheat_calibration: {
    heading: 'PredHeat calibration',
    description: 'What PredHeat predicted, drawn at the time it was for, against what then happened. Dashed lines show predictions.',
    label: 'PredHeat’s earlier predictions against the actual values'
  }
}

/** Show PredHeat's temperatures, heating cost or how well it has been predicting. */
export default function PredheatChart({ data, timezone }: { data: PredheatChartData; timezone?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [hours, setHours] = useStoredState<number>('predbat-chart-predheat-range', 24, [12, 24, 48])
  const [quantity, setQuantity] = useStoredState<'temperature' | 'energy'>('predbat-chart-predheat-calibration', 'temperature', ['temperature', 'energy'])
  const themeRevision = useThemeRevision()
  const window = useMemo(() => predheatWindow(data, hours, timezone), [data, hours, timezone])
  const calibration = data.chart === 'predheat_calibration'
  const view: PredheatView = calibration ? `calibration-${quantity}` : data.chart === 'predheat_cost' ? 'cost' : 'temperatures'
  const lines = predheatLines[view]
  const { heading, description, label } = descriptions[data.chart]

  useEffect(() => {
    if (!canvasRef.current) return
    const styles = getComputedStyle(document.documentElement)
    const text = styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563'
    const grid = styles.getPropertyValue('--color-border').trim() || '#e5e7eb'
    const nowColour = styles.getPropertyValue('--color-warning').trim() || '#f59e0b'
    const now = Date.parse(data.generated_at)
    const cost = data.chart === 'predheat_cost'
    // A currency symbol follows its number directly, as rates are written elsewhere
    const suffix = cost ? data.unit ?? '' : ` ${data.unit ?? '°C'}`
    const isEnergy = (key: string) => key.startsWith('energy_')
    const datasets = lines.map(({ key, label, colour, forecast, stepped }) => ({
      label,
      data: pointsInWindow(gappedPoints(data.series[key]), window),
      borderColor: colour,
      backgroundColor: colour,
      borderWidth: 2,
      borderDash: forecast ? [6, 4] : undefined,
      stepped: stepped ?? false,
      pointRadius: 0,
      cubicInterpolationMode: 'monotone' as const,
      yAxisID: isEnergy(key) ? 'energy' : 'y'
    }))
    const energyDrawn = datasets.some((dataset) => dataset.yAxisID === 'energy' && dataset.data.length > 0)
    const mainDrawn = datasets.some((dataset) => dataset.yAxisID === 'y')
    const chart = new Chart(canvasRef.current, {
      type: 'line',
      data: { datasets },
      plugins: [chartNowMarker('predbat-predheat-now', now, nowColour)],
      options: {
        animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
        interaction: { intersect: false, mode: 'nearest' },
        scales: {
          x: {
            type: 'linear', afterBuildTicks: roundTimeTicks(timezone), min: window.start, max: window.end, grid: { color: grid },
            ticks: { color: text, maxTicksLimit: 9, callback: (value) => formatChartTimestamp(value, { weekday: 'short', hour: '2-digit', minute: '2-digit' }, timezone) }
          },
          y: { display: mainDrawn, beginAtZero: cost, grid: { color: grid }, ticks: { color: text, callback: (value) => `${value}${suffix}` } },
          energy: {
            display: energyDrawn, beginAtZero: true, position: mainDrawn ? 'right' : 'left',
            grid: { color: grid, drawOnChartArea: !mainDrawn }, ticks: { color: text, callback: (value) => `${value} kWh` }
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: (items) => formatChartTimestamp(items[0]?.parsed.x, { weekday: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }, timezone),
            label: (item) => {
              const value = Number(item.parsed.y)
              if (item.dataset.yAxisID === 'energy') return `${item.dataset.label}: ${value.toFixed(2)} kWh`
              return `${item.dataset.label}: ${cost ? formatTwoDecimals(value) : value.toFixed(1)}${suffix}`
            }
          } }
        }
      }
    })
    return () => chart.destroy()
  }, [data, lines, themeRevision, window, timezone])

  return (
    <section className="battery-chart-card" aria-labelledby="predheat-chart-heading">
      <div className="battery-chart-header">
        <div><h2 id="predheat-chart-heading">{heading}</h2><p>{description}</p></div>
        {calibration ? (
          <div className="battery-chart-range" role="group" aria-label="PredHeat calibration">
            {(['temperature', 'energy'] as const).map((name) => <button type="button" className={quantity === name ? 'is-active' : ''} aria-pressed={quantity === name} onClick={() => setQuantity(name)} key={name}>{name === 'energy' ? 'Energy' : 'Temperature'}</button>)}
          </div>
        ) : (
          <div className="battery-chart-range" role="group" aria-label="PredHeat forecast range">
            {[12, 24, 48].map((range) => <button type="button" className={hours === range ? 'is-active' : ''} aria-pressed={hours === range} onClick={() => setHours(range)} key={range}>{range}h</button>)}
          </div>
        )}
      </div>
      <div className="battery-chart-legend" role="group" aria-label="Chart series">
        {lines.map(({ key, label, colour, forecast }) => (
          <span className={`battery-chart-legend-item is-line ${forecast ? 'is-hollow' : ''}`} key={key}>
            <span className="battery-chart-legend-marker" style={{ '--battery-chart-legend-colour': colour } as React.CSSProperties} aria-hidden="true" />{label}
          </span>
        ))}
      </div>
      <div className="battery-chart-canvas"><canvas ref={canvasRef} role="img" aria-label={label} /></div>
    </section>
  )
}
