import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faArrowRight } from '@fortawesome/free-solid-svg-icons'

import ScrollRegion from '../components/ScrollRegion'
import SolarDayChart from '../components/SolarDayChart'
import { SolarForecastSummary } from '../components/SolarForecastCard'
import { conditionIcon } from '../components/weatherIcons'
import WeatherIcon from '../components/WeatherIcon'
import { useOverviewOptions } from '../hooks/useOverviewOptions'
import { useSolarForecast } from '../hooks/useSolarForecast'
import { useWeatherForecast } from '../hooks/useWeatherForecast'
import type { SolarForecastData, SolarForecastDay, SolarForecastTotals } from '../types/solarForecast'
import { formatForecastTemperature, formatWeatherStatus, type WeatherForecast } from '../utils/overview'
import { formatPlanTime, planDateKey } from '../utils/planTime'
import { hourlyWeatherAt, solarDayLabel, solarNumber } from '../utils/solarForecast'
import './SolarPage.css'

type Total = keyof SolarForecastTotals

/** The published versions of each figure, with the one the plan uses first. */
function forecastColumns(calibrated: boolean) {
  const used = calibrated ? { total: 'totalCL', slot: 'pv_estimateCL' } as const : { total: 'total', slot: 'pv_estimate' } as const
  const other = calibrated ? { label: 'Uncalibrated', total: 'total', slot: 'pv_estimate' } as const : { label: 'Calibrated', total: 'totalCL', slot: 'pv_estimateCL' } as const
  return [
    { label: 'Forecast', ...used },
    { label: 'Low (10%)', total: 'total10', slot: 'pv_estimate10' },
    { label: 'High (90%)', total: 'total90', slot: 'pv_estimate90' },
    other
  ] as const
}

/** One day: its figures, its weather and its forecast slots. */
function DaySection({ day, data, generated, weather, timezone }: { day: SolarForecastDay; data: SolarForecastData; generated: number | null; weather: WeatherForecast | null; timezone?: string }) {
  const columns = forecastColumns(data.calibrated)
  const time = (value: string | number) => formatPlanTime(value, timezone, { hour: '2-digit', minute: '2-digit' })
  const label = solarDayLabel(day)
  const slots = day.slots
    .filter((slot) => columns.some((column) => slot[column.slot] > 0))
    .map((slot) => ({ ...slot, weather: weather ? hourlyWeatherAt(weather.hourly, slot.period_start) : undefined }))
  const showWeather = slots.some((slot) => slot.weather)
  const daily = weather?.daily.find((item) => planDateKey(item.datetime, timezone) === day.date)

  const peak = (slot: (typeof columns)[number]['slot']) => day.slots.reduce((best, item) => item[slot] > best[slot] ? item : best)
  // The end of the last slot with sun
  const sunset = slots.length ? Date.parse(slots[slots.length - 1].period_start) + (day.slots.length > 1 ? Date.parse(day.slots[1].period_start) - Date.parse(day.slots[0].period_start) : 0) : 0
  const rows: { label: string; value: (column: (typeof columns)[number]) => string }[] = [{ label: 'Total (kWh)', value: ({ total }) => solarNumber(day[total], 2) }]
  if (day.so_far) {
    const soFar = day.so_far
    const remaining = (total: Total) => day[total] == null || soFar[total] == null ? null : Math.max(0, day[total] - soFar[total])
    rows.push(
      { label: 'Expected by now (kWh)', value: ({ total }) => solarNumber(soFar[total], 2) },
      { label: 'Still to come (kWh)', value: ({ total }) => solarNumber(remaining(total), 2) }
    )
  }
  if (day.now) {
    const { now } = day
    rows.push({ label: 'Power now (kW)', value: ({ total }) => solarNumber(now[total], 2) })
  }
  rows.push({ label: 'Peak power (kW)', value: ({ slot }) => solarNumber(peak(slot)[slot], 2) })
  const headings = columns.map((column) => <th scope="col" key={column.total}>{column.label}</th>)

  return (
    <section className="solar-day" aria-labelledby={`solar-day-${day.date}`}>
      <header>
        <h2 id={`solar-day-${day.date}`}>{label} <small>{new Intl.DateTimeFormat('en-GB', { weekday: day.offset < 2 ? 'long' : undefined, day: 'numeric', month: 'long', timeZone: 'UTC' }).format(new Date(day.date))}</small></h2>
        <a href={`./entity?entity_id=${encodeURIComponent(day.entity_id)}`} className="plan-summary-full-link" aria-label={`Forecast history for ${label}`}>Forecast history <FontAwesomeIcon icon={faArrowRight} /></a>
      </header>

      {daily && (
        <p className="solar-day-weather">
          {daily.condition && <><FontAwesomeIcon icon={conditionIcon(daily.condition)} aria-hidden="true" /><strong>{formatWeatherStatus(daily.condition)}</strong></>}
          <span>High {formatForecastTemperature(daily.temperature)} · Low {formatForecastTemperature(daily.templow)}</span>
          {daily.precipitation_probability != null && <span>{Math.round(daily.precipitation_probability)}% chance of rain</span>}
          {!!daily.precipitation && <span>{daily.precipitation} {weather?.precipitation_unit || 'mm'} of rain or snow</span>}
        </p>
      )}

      {!!day.hours?.length && <SolarDayChart hours={day.hours} measured={data.measured} weather={weather} timezone={timezone} />}

      {day.offset === 0 && generated !== null && <p>Generated so far: <strong>{solarNumber(generated, 2)} kWh</strong></p>}
      <ScrollRegion className="solar-table" label={`${label}'s totals`}>
        <table>
          <thead><tr><th scope="col">Figure</th>{headings}</tr></thead>
          <tbody>
            {rows.map((row) => <tr key={row.label}><th scope="row">{row.label}</th>{columns.map((column) => <td key={column.total}>{row.value(column)}</td>)}</tr>)}
          </tbody>
        </table>
      </ScrollRegion>

      {slots.length ? (
        <details>
          <summary>Power through the day, {time(slots[0].period_start)}–{time(sunset)}, peak {time(peak(columns[0].slot).period_start)}</summary>
          <p>Power in kW</p>
          <ScrollRegion className="solar-table" label={`${label}'s forecast through the day`}>
            <table className={showWeather ? 'has-weather' : undefined}>
              <thead><tr><th scope="col">Time</th>{headings}{showWeather && <th scope="col">Weather</th>}</tr></thead>
              <tbody>
                {slots.map((slot) => (
                  <tr key={slot.period_start}>
                    <th scope="row">{time(slot.period_start)}</th>
                    {columns.map((column) => <td key={column.total}>{solarNumber(slot[column.slot], 2)}</td>)}
                    {showWeather && (
                      <td>
                        {slot.weather && (
                          <span className="solar-slot-weather">
                            <WeatherIcon condition={slot.weather.condition} />
                            <span>{formatForecastTemperature(slot.weather.temperature)}</span>
                            {(slot.weather.precipitation_probability ?? 0) >= 20 && <small>{Math.round(slot.weather.precipitation_probability!)}%<span className="visually-hidden"> chance of rain</span></small>}
                          </span>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollRegion>
        </details>
      ) : <p>No solar is forecast for this day.</p>}
    </section>
  )
}

/** Solar Forecast page: the Dashboard card's summary, then every forecast figure for each day, with the weather if that is turned on. */
export default function SolarPage({ generatedToday, timezone }: { generatedToday: number | null; timezone?: string }) {
  const { data, error } = useSolarForecast()
  const weatherEnabled = useOverviewOptions().detailedWeather.enabled
  const weather = useWeatherForecast(weatherEnabled)
  const generated = data?.measured ? generatedToday : null

  return (
    <div className="solar-page">
      <header className="solar-page-header">
        <div>
          <h1>Solar Forecast</h1>
          {!!data?.days.length && <p>Generation should land between Low and High on most days. {data.calibrated ? 'Uncalibrated is the forecast before Predbat adjusts it to your past generation.' : 'Calibrated is the forecast adjusted to your past generation, which Predbat isn\'t using.'}</p>}
        </div>
        {!weatherEnabled && <a href="./theme#overview-options" className="plan-summary-full-link">Add the weather forecast <FontAwesomeIcon icon={faArrowRight} /></a>}
      </header>
      {data?.days.length ? (
        <>
          <SolarForecastSummary data={data} error={error} generated={generated} />
          {data.days.map((day) => <DaySection day={day} data={data} generated={generated} weather={weather} timezone={timezone} key={day.date} />)}
        </>
      ) : <p role="status">{data ? 'Predbat has no solar forecast.' : error ? 'The solar forecast is unavailable. Trying again every minute.' : 'Loading the solar forecast…'}</p>}
    </div>
  )
}
