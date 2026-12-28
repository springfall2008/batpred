import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowRight, faArrowTrendDown, faArrowTrendUp, faSun } from '@fortawesome/free-solid-svg-icons'

import { useSolarForecast } from '../hooks/useSolarForecast'
import type { SolarForecastData, SolarForecastDay, SolarForecastTotals } from '../types/solarForecast'
import { solarDayLabel, solarEnergy, solarNumber } from '../utils/solarForecast'
import './PlanSummary.css'
import './SolarForecastCard.css'

const SUMMARY_DAYS = 4

/** What has been generated against what the forecast expected by now. */
function Comparison({ generated, expected }: { generated: number; expected: number }) {
  const difference = generated - expected
  const level = Math.abs(difference) < 0.05
  if (level && expected < 0.05) return null
  return (
    <span className={`metric-detail ${level ? '' : difference > 0 ? 'rate-good' : 'rate-bad'}`}>
      <FontAwesomeIcon icon={level ? faArrowRight : difference > 0 ? faArrowTrendUp : faArrowTrendDown} aria-hidden="true" />
      <span>{level ? 'On forecast so far' : `${solarEnergy(Math.abs(difference))} ${difference > 0 ? 'above' : 'below'} forecast so far`}</span>
    </span>
  )
}

const sun = <FontAwesomeIcon icon={faSun} className="solar-forecast-sun" aria-hidden="true" />

function DayBox({ day, used, generated }: { day: SolarForecastDay; used: keyof SolarForecastTotals; generated: number | null }) {
  const forecast = day[used]
  const range = <span className="metric-detail">Low {solarNumber(day.total10, 1)} · High {solarEnergy(day.total90)}</span>

  if (day.offset !== 0 || generated === null) {
    return (
      <div className="plan-summary-metric">
        <span className="metric-label">{sun}{solarDayLabel(day)}</span>
        <strong className="metric-value">{solarEnergy(forecast)}</strong>
        {range}
      </div>
    )
  }

  return (
    <div className="plan-summary-metric">
      <span className="metric-label">{sun}Generated today</span>
      <strong className="metric-value">{solarEnergy(generated)}</strong>
      <div className="solar-forecast-bar"><span style={{ width: `${forecast ? Math.min(100, generated / forecast * 100) : 0}%` }} /></div>
      <span className="metric-detail">of {solarEnergy(forecast)} forecast</span>
      {day.so_far?.[used] != null && <Comparison generated={generated} expected={day.so_far[used]} />}
    </div>
  )
}

/** Today's generation against its forecast and the next three days, on the Dashboard and at the top of the Solar Forecast page. */
export function SolarForecastSummary({ data, error, generated, showPageLink = false }: { data: SolarForecastData; error: boolean; generated: number | null; showPageLink?: boolean }) {
  return (
    <section className="plan-summary solar-forecast-summary">
      <div className="plan-summary-header">
        <h2>{showPageLink ? 'Solar Forecast' : 'Summary'}</h2>
        <small className="solar-forecast-stale" role="status">{error && 'Refresh failed · showing the previous forecast'}</small>
        {showPageLink && (
          <a href="./solar" className="plan-summary-full-link">
            View full solar forecast
            <FontAwesomeIcon icon={faArrowRight} />
          </a>
        )}
      </div>
      <div className="plan-summary-metrics">
        {data.days.slice(0, SUMMARY_DAYS).map((day) => <DayBox day={day} used={data.calibrated ? 'totalCL' : 'total'} generated={generated} key={day.date} />)}
      </div>
    </section>
  )
}

/** The Dashboard's card. */
export default function SolarForecastCard({ generatedToday }: { generatedToday: number | null }) {
  const { data, error } = useSolarForecast()

  // Nothing to show without solar panels; a failed first load says so instead
  if (!data) return error ? <section className="plan-summary"><h2>Solar Forecast</h2><p>The solar forecast is unavailable. Trying again every minute.</p></section> : null
  if (!data.days.length) return null
  return <SolarForecastSummary data={data} error={error} generated={data.measured ? generatedToday : null} showPageLink />
}
