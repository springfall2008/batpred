import type { SolarForecastDay } from '../types/solarForecast'
import type { ForecastItem } from './overview'

export const solarNumber = (value: number | null | undefined, digits: number) => value == null ? '—' : value.toFixed(digits)
export const solarEnergy = (value: number | null | undefined) => value == null ? '—' : `${solarNumber(value, 1)} kWh`

export function solarDayLabel(day: Pick<SolarForecastDay, 'offset' | 'date'>) {
  if (day.offset === 0) return 'Today'
  if (day.offset === 1) return 'Tomorrow'
  // The date is already the day in Predbat's time zone, so it is formatted without moving it to another
  return new Intl.DateTimeFormat('en-GB', { weekday: 'long', timeZone: 'UTC' }).format(new Date(day.date))
}

/** The hourly weather that covers a time, or undefined where the provider's hours have run out or not begun. */
export function hourlyWeatherAt(hourly: ForecastItem[], time: string): ForecastItem | undefined {
  const start = Date.parse(time)
  return hourly.find((item) => {
    const age = start - Date.parse(item.datetime)
    return age >= 0 && age < 3_600_000
  })
}
