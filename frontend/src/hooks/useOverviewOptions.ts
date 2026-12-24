import { useStoredState } from './useStoredState'

const ON_OFF = ['on', 'off'] as const

/** Overview display options, kept per browser so a wall tablet can differ from a desktop. */
export function useOverviewOptions() {
  const [weatherEffects, setWeatherEffects] = useStoredState('predbat-overview-weather-effects', 'on', ON_OFF)
  const [detailedWeather, setDetailedWeather] = useStoredState('predbat-overview-detailed-weather', 'off', ON_OFF)
  const [dailyForecast, setDailyForecast] = useStoredState('predbat-overview-daily-forecast', 'on', ON_OFF)
  const [carWhenPluggedIn, setCarWhenPluggedIn] = useStoredState('predbat-overview-car-when-plugged-in', 'off', ON_OFF)
  const [decorations, setDecorations] = useStoredState('predbat-overview-decorations', 'on', ON_OFF)
  const option = (value: 'on' | 'off', set: (value: 'on' | 'off') => void) => ({ enabled: value === 'on', set: (enabled: boolean) => set(enabled ? 'on' : 'off') })
  return {
    weatherEffects: option(weatherEffects, setWeatherEffects),
    detailedWeather: option(detailedWeather, setDetailedWeather),
    dailyForecast: option(dailyForecast, setDailyForecast),
    carWhenPluggedIn: option(carWhenPluggedIn, setCarWhenPluggedIn),
    decorations: option(decorations, setDecorations)
  }
}
