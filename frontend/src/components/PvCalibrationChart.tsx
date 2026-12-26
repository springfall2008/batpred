import { useEffect, useMemo, useRef } from 'react'
import { Chart, LinearScale, LineController, LineElement, PointElement, Tooltip } from 'chart.js'

import { useThemeRevision } from '../hooks/useThemeRevision'
import type { PvCalibrationChartData } from '../types/charts'
import { formatChartTimestamp } from '../utils/chartZoom'
import { dayLines, dayTimestamp, maxDrawnRatio, minuteLabel, slotLines, type EvidenceLine, type EvidencePoint } from '../utils/pvCalibration'

import './BatteryChart.css'
import './PvCalibrationChart.css'

Chart.register(LineController, LineElement, PointElement, LinearScale, Tooltip)

const dayLabel = (day: number) => formatChartTimestamp(dayTimestamp(day), { weekday: 'short', day: 'numeric', month: 'short' }, 'UTC')

/** A colour at the given strength, as #rrggbbaa. */
function faded(colour: string, strength: number) {
  return `${colour}${Math.round(strength * 255).toString(16).padStart(2, '0')}`
}

/** Dots of actual / forecast against the unshrunk and applied factors, by time of day or by day. */
function EvidenceChart({ lines, axis, label }: { lines: EvidenceLine[]; axis: 'time' | 'day'; label: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const themeRevision = useThemeRevision()

  useEffect(() => {
    if (!canvasRef.current) return
    const styles = getComputedStyle(document.documentElement)
    const text = styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563'
    const grid = styles.getPropertyValue('--color-border').trim() || '#e5e7eb'
    const days = lines.flatMap((line) => line.points.map((point) => point.x))
    const format = axis === 'time' ? minuteLabel : dayLabel
    const range = axis === 'time'
      ? { min: 0, max: 24 * 60 }
      : { min: days.reduce((first, day) => Math.min(first, day), Infinity) - 0.5, max: days.reduce((last, day) => Math.max(last, day), -Infinity) + 0.5 }
    const chart = new Chart(canvasRef.current, {
      type: 'line',
      data: {
        datasets: lines.map(({ label, colour, points, kind, radii, strengths }) => {
          const isLine = kind === 'line' || kind === 'dotted'
          return {
            label,
            data: points,
            // Room for a dot on the edge of the chart, such as a down day at 0
            clip: 8,
            showLine: isLine,
            borderColor: colour,
            borderWidth: kind === 'line' ? 3 : 2,
            borderDash: kind === 'dotted' ? [2, 4] : undefined,
            pointRadius: isLine ? 0 : radii ?? 4,
            pointHitRadius: 4,
            pointBorderWidth: kind === 'hollow' ? 1.5 : 0,
            pointBorderColor: colour,
            pointBackgroundColor: kind === 'hollow' ? 'transparent' : strengths ? strengths.map((strength) => faded(colour, strength)) : colour,
            // Chart.js draws the first dataset on top; keep the factors above the dots
            order: isLine ? 0 : 1
          }
        })
      },
      options: {
        animation: false, responsive: true, maintainAspectRatio: false, parsing: false,
        interaction: { intersect: true, mode: 'nearest' },
        scales: {
          x: { type: 'linear', ...range, grid: { color: grid }, ticks: { color: text, maxRotation: 0, autoSkipPadding: 10, ...(axis === 'time' ? { stepSize: 120 } : { precision: 0, includeBounds: false }), callback: (value) => format(Number(value)) } },
          y: {
            min: 0, max: maxDrawnRatio, title: { display: true, text: 'Actual / forecast', color: text }, ticks: { color: text },
            // A ratio of 1 is no correction, so its line stands out
            grid: { color: (context) => context.tick?.value === 1 ? text : grid }
          }
        },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: (items) => items[0] ? format(Number(items[0].parsed.x)) : '',
            label: (item) => {
              const { ratio, kwh } = item.raw as EvidencePoint
              const value = `${item.dataset.label}: ${(ratio ?? Number(item.parsed.y)).toFixed(2)}`
              return kwh === undefined ? value : `${value} of the ${kwh.toFixed(2)} kWh forecast`
            }
          } }
        }
      }
    })
    return () => chart.destroy()
  }, [lines, axis, themeRevision])

  return <>
    <div className="battery-chart-legend" role="group" aria-label="Chart series">
      {lines.filter((line) => line.points.length > 0).map(({ label, colour, kind }) => (
        <span className={`battery-chart-legend-item power-chart-legend-item ${kind === 'line' || kind === 'dotted' ? 'is-line' : ''} ${kind === 'hollow' ? 'is-hollow' : ''} ${kind === 'dotted' ? 'is-dotted' : ''}`} key={label}>
          <span className="battery-chart-legend-marker" style={{ '--battery-chart-legend-colour': colour } as React.CSSProperties} aria-hidden="true" />{label}
        </span>
      ))}
    </div>
    <div className={`pv-calibration-canvas is-${axis}`}><canvas ref={canvasRef} role="img" aria-label={label} /></div>
  </>
}

/** Show whether PV calibration is on, what it has learnt and the evidence behind it. */
export default function PvCalibrationChart({ data }: { data: PvCalibrationChartData }) {
  const slots = useMemo(() => data.slots && slotLines(data.slots), [data.slots])
  const days = useMemo(() => data.days && dayLines(data.days), [data.days])

  return (
    <section className="battery-chart-card pv-calibration" aria-labelledby="pv-calibration-heading">
      <h2 id="pv-calibration-heading">PV calibration</h2>
      {data.rows.length > 0 && (
        <table className="pv-calibration-status">
          <tbody>
            {data.rows.filter(([, value]) => value).map(([label, value]) => (
              <tr key={label}><th scope="row">{label}</th><td>{label === 'Calibration' ? <span className={`pv-calibration-state ${data.state === 'On' ? 'is-on' : ''}`}>{value}</span> : value}</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {data.description && <p>{data.description}</p>}
      {data.message && <p role="status">{data.message}</p>}
      {slots && <><h3>Half-hour slots</h3><EvidenceChart lines={slots} axis="time" label="Actual against forecast solar for every stored half hour, with the unshrunk and applied factors" /></>}
      {days && <><h3>Days</h3><EvidenceChart lines={days} axis="day" label="Actual against forecast solar for each stored day, with the unshrunk and applied day factors" /></>}
      {data.bands && data.bands.length > 0 && (
        <div className="pv-calibration-bands" tabIndex={0} role="region" aria-label="Calibration bands">
          <table>
            <thead><tr>{['Time', 'Forecast kWh', 'Actual kWh', 'Unshrunk', 'Applied', 'Points'].map((heading) => <th scope="col" key={heading}>{heading}</th>)}</tr></thead>
            <tbody>
              {data.bands.map((band) => (
                <tr key={band.time}><th scope="row">{band.time}</th><td>{band.forecast_kwh.toFixed(2)}</td><td>{band.actual_kwh.toFixed(2)}</td><td>{band.unshrunk.toFixed(2)}</td><td>{band.applied.toFixed(2)}</td><td>{band.points}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
