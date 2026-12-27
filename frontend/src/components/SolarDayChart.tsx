import { useEffect, useRef } from 'react'
import { Chart, LinearScale, LineController, LineElement, PointElement, Tooltip } from 'chart.js'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowRight } from '@fortawesome/free-solid-svg-icons'

import WeatherIcon from './WeatherIcon'
import { useThemeRevision } from '../hooks/useThemeRevision'
import type { SolarForecastDay } from '../types/solarForecast'
import { formatForecastTemperature, type ForecastItem, type WeatherForecast } from '../utils/overview'
import { formatPlanTime } from '../utils/planTime'
import { hourlyWeatherAt, solarNumber } from '../utils/solarForecast'
import { SELECTED_CHART_KEY } from '../utils/uiNavigation'
import './BatteryChart.css'
import './SolarDayChart.css'

Chart.register(LineController, LineElement, PointElement, LinearScale, Tooltip)

/** The row headings' width, which the chart's axis matches so that each point sits above its hour. Fits "0.08 kW". */
const AXIS_WIDTH = 60

const percent = (value: number | null | undefined) => value == null ? '–' : `${Math.round(value)}%`

/** The Charts page opens on the chart it last showed. */
function chooseSolarChart() {
  try {
    localStorage.setItem(SELECTED_CHART_KEY, 'solar')
  } catch {
    // Without storage the page opens on its first chart
  }
}

/** Today's solar forecast and generation by the hour, with the weather for each hour below it. */
export default function SolarDayChart({ hours, measured, weather, timezone }: { hours: NonNullable<SolarForecastDay['hours']>; measured: boolean; weather: WeatherForecast | null; timezone?: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const themeRevision = useThemeRevision()
  const labels = hours.map(({ start }) => formatPlanTime(start, timezone, { hour: '2-digit', minute: '2-digit' }))
  const items = hours.map(({ start }) => weather ? hourlyWeatherAt(weather.hourly, start) : undefined)
  // Each poll brings new arrays, so the chart is redrawn only when what it shows has changed
  const chartKey = JSON.stringify([labels, hours, measured])

  useEffect(() => {
    if (!canvasRef.current) return
    const [names, values, showGenerated] = JSON.parse(chartKey) as [string[], typeof hours, boolean]
    const styles = getComputedStyle(document.documentElement)
    const colour = (name: string) => styles.getPropertyValue(name).trim()
    const line = (label: string, key: 'forecast' | 'generated', lineColour: string) => ({
      label,
      data: values.map((hour, x) => ({ x, y: hour[key] as number })),
      borderColor: lineColour,
      backgroundColor: lineColour,
      borderWidth: 3,
      pointRadius: 3,
      cubicInterpolationMode: 'monotone' as const
    })
    const chart = new Chart(canvasRef.current, {
      type: 'line',
      data: { datasets: [line('Forecast', 'forecast', colour('--color-current')), ...(showGenerated ? [line('Generated', 'generated', colour('--color-flow-solar'))] : [])] },
      options: {
        animation: false,
        responsive: true,
        maintainAspectRatio: false,
        layout: { autoPadding: false },
        interaction: { intersect: false, mode: 'index' },
        scales: {
          x: { type: 'linear', min: -0.5, max: values.length - 0.5, display: false },
          y: {
            beginAtZero: true,
            // Keeps the labels to two decimals on the dullest days
            suggestedMax: 0.1,
            afterFit: (scale) => { scale.width = AXIS_WIDTH },
            grid: { color: colour('--color-border') },
            ticks: { color: colour('--color-text-secondary'), maxTicksLimit: 5, callback: (value) => `${value} kW` }
          }
        },
        plugins: {
          legend: { display: false },
          zoom: { pan: { enabled: false }, zoom: { wheel: { enabled: false }, pinch: { enabled: false }, drag: { enabled: false } } },
          tooltip: {
            callbacks: {
              title: (points) => names[points[0]?.dataIndex] ?? '',
              label: (point) => `${point.dataset.label}: ${Number(point.parsed.y).toFixed(2)} kW`
            }
          }
        }
      }
    })
    return () => chart.destroy()
  }, [chartKey, themeRevision])

  // Not every weather integration reports every figure
  const rows: { label: string; shown: boolean; cell: (item: ForecastItem) => React.ReactNode }[] = [
    { label: 'Sky', shown: true, cell: (item) => <WeatherIcon condition={item.condition} /> },
    { label: 'Temp', shown: true, cell: (item) => formatForecastTemperature(item.temperature) },
    { label: 'Cloud', shown: items.some((item) => item?.cloud_coverage != null), cell: (item) => percent(item.cloud_coverage) },
    { label: 'Rain', shown: items.some((item) => item?.precipitation_probability != null), cell: (item) => percent(item.precipitation_probability) }
  ]

  return (
    <div className="solar-day-chart">
      <div className="solar-day-chart-header">
        <div className="battery-chart-legend">
          {[['Forecast', '--color-current'], ...(measured ? [['Generated', '--color-flow-solar']] : [])].map(([name, colour]) => (
            <span className="battery-chart-legend-item is-line" key={name}>
              <span className="battery-chart-legend-marker" style={{ '--battery-chart-legend-colour': `var(${colour})` } as React.CSSProperties} aria-hidden="true" />{name}
            </span>
          ))}
        </div>
        <a href="./charts" className="plan-summary-full-link" onClick={chooseSolarChart}>View solar chart <FontAwesomeIcon icon={faArrowRight} /></a>
      </div>
      <div className="solar-day-chart-scroll" tabIndex={0} role="region" aria-label="Today by the hour">
        <div style={{ '--solar-hours': hours.length, '--solar-axis': `${AXIS_WIDTH}px` } as React.CSSProperties}>
          <div className="solar-day-chart-canvas"><canvas ref={canvasRef} role="img" aria-label="Line graph of today's forecast and generated solar power by the hour" /></div>
          <table>
            <thead><tr><th scope="col">Time</th>{labels.map((label, index) => <th scope="col" key={hours[index].start}>{label}</th>)}</tr></thead>
            <tbody>
              {/* The graph's figures, for screen readers */}
              {([['Forecast (kW)', 'forecast'], ...(measured ? [['Generated (kW)', 'generated']] : [])] as [string, 'forecast' | 'generated'][]).map(([label, key]) => (
                <tr className="is-spoken" key={key}><th scope="row"><span className="visually-hidden">{label}</span></th>{hours.map((hour) => <td key={hour.start}><span className="visually-hidden">{solarNumber(hour[key], 2)}</span></td>)}</tr>
              ))}
              {items.some(Boolean) && rows.filter((row) => row.shown).map((row) => (
                <tr key={row.label}><th scope="row">{row.label}</th>{items.map((item, index) => <td key={hours[index].start}>{item && row.cell(item)}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
