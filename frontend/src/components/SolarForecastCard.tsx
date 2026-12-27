import { useEffect, useId, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowRight, faArrowTrendDown, faArrowTrendUp, faMinus, faPlus } from '@fortawesome/free-solid-svg-icons'

import type { SolarForecastData, SolarForecastDay, SolarForecastTotals } from '../types/solarForecast'
import { formatPlanTime } from '../utils/planTime'
import { pollWhileVisible } from '../utils/polling'
import './PlanSummary.css'
import './SolarForecastCard.css'

const SUMMARY_DAYS = 4

const number = (value: number | null | undefined, digits: number) => value == null ? '—' : value.toFixed(digits)
const energy = (value: number | null | undefined) => value == null ? '—' : `${number(value, 1)} kWh`

function dayLabel(day: SolarForecastDay) {
  if (day.offset === 0) return 'Today'
  if (day.offset === 1) return 'Tomorrow'
  // The date is already the day in Predbat's time zone, so it is formatted without moving it to another
  return new Intl.DateTimeFormat('en-GB', { weekday: 'long', timeZone: 'UTC' }).format(new Date(day.date))
}

/** What has been generated against what the forecast expected by now. */
function Comparison({ generated, expected }: { generated: number; expected: number }) {
  const difference = generated - expected
  const level = Math.abs(difference) < 0.05
  if (level && expected < 0.05) return null
  return (
    <span className={`metric-detail ${level ? '' : difference > 0 ? 'rate-good' : 'rate-bad'}`}>
      <FontAwesomeIcon icon={level ? faArrowRight : difference > 0 ? faArrowTrendUp : faArrowTrendDown} aria-hidden="true" />
      <span>{level ? 'On forecast so far' : `${energy(Math.abs(difference))} ${difference > 0 ? 'above' : 'below'} forecast so far`}</span>
    </span>
  )
}

function DayBox({ day, used, generated }: { day: SolarForecastDay; used: keyof SolarForecastTotals; generated: number | null }) {
  const forecast = day[used]
  const range = <span className="metric-detail">Low {number(day.total10, 1)} · High {energy(day.total90)}</span>

  if (day.offset !== 0 || generated === null) {
    return (
      <div className="plan-summary-metric">
        <span className="metric-label">{dayLabel(day)}</span>
        <strong className="metric-value solar-forecast-value">{energy(forecast)}</strong>
        {range}
      </div>
    )
  }

  return (
    <div className="plan-summary-metric">
      <span className="metric-label">Generated today</span>
      <strong className="metric-value solar-forecast-value">{energy(generated)}</strong>
      <div className="solar-forecast-bar"><span style={{ width: `${forecast ? Math.min(100, generated / forecast * 100) : 0}%` }} /></div>
      <span className="metric-detail">of {energy(forecast)} forecast</span>
      {day.so_far?.[used] != null && <Comparison generated={generated} expected={day.so_far[used]} />}
    </div>
  )
}

/** Every published forecast figure: each day's totals, today so far, and the slots of one day. */
function SolarForecastDetails({ data, generated, timezone }: { data: SolarForecastData; generated: number | null; timezone?: string }) {
  const [date, setDate] = useState(data.days[0].date)
  const day = data.days.find((item) => item.date === date) ?? data.days[0]
  const today = data.days.find((item) => item.offset === 0)
  const calibrated = { total: 'totalCL', slot: 'pv_estimateCL' } as const
  const uncalibrated = { total: 'total', slot: 'pv_estimate' } as const
  const columns = [
    { label: 'Forecast', ...(data.calibrated ? calibrated : uncalibrated) },
    { label: 'Low (10%)', total: 'total10', slot: 'pv_estimate10' },
    { label: 'High (90%)', total: 'total90', slot: 'pv_estimate90' },
    data.calibrated ? { label: 'Uncalibrated', ...uncalibrated } : { label: 'Calibrated', ...calibrated }
  ] as const
  const sunny = day.slots.filter((slot) => columns.some((column) => slot[column.slot] > 0))
  const remaining = (key: keyof SolarForecastTotals) => today?.[key] == null || today.so_far?.[key] == null ? null : Math.max(0, today[key] - today.so_far[key])
  const headings = columns.map((column) => <th scope="col" key={column.total}>{column.label}</th>)

  return (
    <div className="solar-forecast-details">
      <h3>Daily totals (kWh)</h3>
      <div className="solar-forecast-table" tabIndex={0} role="region" aria-label="Daily solar forecast">
        <table>
          <thead><tr><th scope="col">Day</th>{headings}</tr></thead>
          <tbody>
            {data.days.map((item) => (
              <tr key={item.date}>
                <th scope="row"><a href={`./entity?entity_id=${encodeURIComponent(item.entity_id)}`}>{dayLabel(item)}</a></th>
                {columns.map((column) => <td key={column.total}>{number(item[column.total], 2)}</td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {today && (
        <>
          <h3>Today so far</h3>
          <div className="solar-forecast-table" tabIndex={0} role="region" aria-label="Today's solar forecast so far">
            <table>
              <thead><tr><th scope="col">Figure</th>{headings}</tr></thead>
              <tbody>
                <tr><th scope="row">Expected by now (kWh)</th>{columns.map(({ total }) => <td key={total}>{number(today.so_far?.[total], 2)}</td>)}</tr>
                <tr><th scope="row">Still to come (kWh)</th>{columns.map(({ total }) => <td key={total}>{number(remaining(total), 2)}</td>)}</tr>
                <tr><th scope="row">Power now (kW)</th>{columns.map(({ total }) => <td key={total}>{number(today.now?.[total], 2)}</td>)}</tr>
              </tbody>
            </table>
          </div>
          {generated !== null && <p>Generated so far: {number(generated, 2)} kWh</p>}
        </>
      )}

      <h3>Power through the day (kW)</h3>
      <div className="solar-forecast-days" role="group" aria-label="Day to show">
        {data.days.map((item) => <button type="button" className="button" aria-pressed={item === day} key={item.date} onClick={() => setDate(item.date)}>{dayLabel(item)}</button>)}
      </div>
      {sunny.length ? (
        <div className="solar-forecast-table" tabIndex={0} role="region" aria-label={`Solar forecast through the day, ${dayLabel(day)}`}>
          <table>
            <thead><tr><th scope="col">Time</th>{headings}</tr></thead>
            <tbody>
              {sunny.map((slot) => (
                <tr key={slot.period_start}>
                  <th scope="row">{formatPlanTime(slot.period_start, timezone, { hour: '2-digit', minute: '2-digit' })}</th>
                  {columns.map((column) => <td key={column.total}>{number(slot[column.slot], 2)}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p>No solar is forecast for this day.</p>}
    </div>
  )
}

/** Dashboard card: today's generation against its forecast and the next three days, with every forecast figure behind the plus button. */
export default function SolarForecastCard({ generatedToday, timezone }: { generatedToday: number | null; timezone?: string }) {
  const [data, setData] = useState<SolarForecastData | null>(null)
  const [error, setError] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const detailsId = useId()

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

  // Nothing to show without solar panels; a failed first load says so instead
  if (!data?.days.length && !error) return null
  const generated = data?.measured ? generatedToday : null

  return (
    <section className="plan-summary solar-forecast" aria-labelledby={`${detailsId}-title`}>
      <div className="plan-summary-header">
        <h2 id={`${detailsId}-title`}>Solar Forecast</h2>
        {error && data && <small>Refresh failed · showing the previous forecast</small>}
      </div>
      {data?.days.length ? (
        <>
          <div className="plan-summary-metrics">
            {data.days.slice(0, SUMMARY_DAYS).map((day) => <DayBox day={day} used={data.calibrated ? 'totalCL' : 'total'} generated={generated} key={day.date} />)}
          </div>
          {expanded && <div id={detailsId}><SolarForecastDetails data={data} generated={generated} timezone={timezone} /></div>}
          <button type="button" className="button solar-forecast-expand" aria-expanded={expanded} aria-controls={expanded ? detailsId : undefined} aria-label={expanded ? 'Hide the full solar forecast' : 'Show the full solar forecast'} title={expanded ? 'Show less' : 'Show all forecast data'} onClick={() => setExpanded(!expanded)}>
            <FontAwesomeIcon icon={expanded ? faMinus : faPlus} aria-hidden="true" />
          </button>
        </>
      ) : <p>The solar forecast is unavailable.</p>}
    </section>
  )
}
