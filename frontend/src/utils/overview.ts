import type { PlanRow } from '../types/plan'
import type { PowerFlowData } from '../types/powerFlow'
import { getEffectivePlanState, hasCarHoldBeforeExport } from './plan'
import { planDateKey } from './planTime'

export type OverviewAction = {
  label: string
  startsAt: string | null
  endsAt: string | null
  limit: number | null
}

type Point = {
  x: number
  y: number
}

type Rect = Point & {
  width: number
  height: number
}

const ACTION_LABELS: Record<string, string> = {
  Chrg: 'Charge',
  HoldChrg: 'Hold Charge',
  FrzChrg: 'Freeze Charge',
  Exp: 'Export',
  HoldExp: 'Hold Export',
  FrzExp: 'Freeze Export',
  'Hold for car': 'Hold for Car',
  'Demand, Hold for car': 'Hold for Car',
  'Hold for iBoost': 'Hold for iBoost',
  'Demand, Hold for iBoost': 'Hold for iBoost',
  'No Charge': 'No Charge',
  Demand: 'Demand'
}

/** Expand Predbat's compact plan states into dashboard labels. */
export function formatOverviewAction(state: string): string {
  return ACTION_LABELS[state] ?? state ?? 'Unknown'
}

function formatOverviewRowAction(row: PlanRow): string {
  return hasCarHoldBeforeExport(row)
    ? 'Hold for Car → Export'
    : formatOverviewAction(getEffectivePlanState(row))
}

/** Return the current plan action and the next distinct action. */
export function getOverviewActions(rows: PlanRow[], now = new Date()): { current: OverviewAction; next: OverviewAction } {
  if (rows.length === 0) {
    return {
      current: { label: 'No plan available', startsAt: null, endsAt: null, limit: null },
      next: { label: 'No scheduled action', startsAt: null, endsAt: null, limit: null }
    }
  }

  const currentIndex = rows.findLastIndex((row) => new Date(row.time) <= now)
  const resolvedIndex = currentIndex >= 0 ? currentIndex : 0
  const currentRow = rows[resolvedIndex]
  const currentLabel = formatOverviewRowAction(currentRow)
  const nextOffset = rows.slice(resolvedIndex + 1).findIndex((row) => formatOverviewRowAction(row) !== currentLabel)
  const nextIndex = nextOffset >= 0 ? resolvedIndex + 1 + nextOffset : -1
  const nextRow = nextIndex >= 0 ? rows[nextIndex] : undefined
  const currentActionRows = nextIndex >= 0 ? rows.slice(resolvedIndex, nextIndex) : rows.slice(resolvedIndex)
  const currentTarget = currentActionRows[currentActionRows.length - 1]?.state_target?.trim()
  const parsedCurrentLimit = currentTarget ? Number(currentTarget) : Number.NaN
  const current = {
    label: currentLabel,
    startsAt: currentRow.time,
    endsAt: nextRow?.time ?? null,
    limit: Number.isNaN(parsedCurrentLimit) ? null : parsedCurrentLimit
  }

  if (!nextRow) {
    return {
      current,
      next: { label: 'No scheduled action', startsAt: null, endsAt: null, limit: null }
    }
  }

  const nextLabel = formatOverviewRowAction(nextRow)
  const followingRows = rows.slice(nextIndex)
  const endOffset = followingRows.findIndex((row) => formatOverviewRowAction(row) !== nextLabel)
  const actionRows = endOffset >= 0 ? followingRows.slice(0, endOffset) : followingRows
  const finalTarget = actionRows[actionRows.length - 1]?.state_target?.trim()
  const parsedLimit = finalTarget ? Number(finalTarget) : Number.NaN

  return {
    current,
    next: {
      label: nextLabel,
      startsAt: nextRow.time,
      endsAt: endOffset >= 0 ? followingRows[endOffset].time : null,
      limit: Number.isNaN(parsedLimit) ? null : parsedLimit
    }
  }
}

/** Fixed pseudo-random spread from 0 to 1 (no Math.random), so the rain and wind don't reshuffle on every render. */
export function rainSpread(index: number, salt: number): number {
  let hash = Math.imul(index ^ Math.imul(salt, 0x9e3779b9), 0x85ebca6b)
  hash = Math.imul(hash ^ (hash >>> 13), 0xc2b2ae35)
  return ((hash ^ (hash >>> 16)) >>> 0) / 4294967296
}

/** Select the matching transparent house render without changing its dimensions. */
export function getOverviewSceneKey(sunState: string | null, hasCar: boolean, hasHeatPump: boolean, hasSnow = false): string {
  const time = sunState === 'below_horizon' ? 'night' : 'day'
  const features = [hasCar ? 'car' : '', hasHeatPump ? 'heat-pump' : ''].filter(Boolean)
  const scene = features.length > 0 ? [time, ...features] : [time, 'house']
  if (hasSnow) scene.push('snow')
  return scene.join('-')
}

/** Map a point on the 1500 x 1200 house artwork into the stage connector SVG. */
export function mapOverviewImagePoint(point: Point, imageSize: Point, imageRect: Rect, stageRect: Rect, stageViewBox: Point): Point {
  const renderedX = imageRect.x - stageRect.x + point.x / imageSize.x * imageRect.width
  const renderedY = imageRect.y - stageRect.y + point.y / imageSize.y * imageRect.height

  return {
    x: renderedX * stageViewBox.x / stageRect.width,
    y: renderedY * stageViewBox.y / stageRect.height
  }
}

/** Use a muted headline whenever the displayed power rounds to zero watts. */
export function getOverviewPowerTone(watts: number, activeTone = ''): string {
  return Math.round(Math.abs(watts)) === 0 ? 'is-muted' : activeTone
}

/** Format the optional carbon figures shown beneath the Grid card values. */
export function getOverviewCarbonValues(
  enabled: boolean,
  row: Pick<PlanRow, 'carbon_intensity' | 'total_carbon'> | undefined
): { intensity: string | null; total: string | null } {
  if (!enabled || !row) return { intensity: null, total: null }

  return {
    intensity: typeof row.carbon_intensity === 'number' && Number.isFinite(row.carbon_intensity)
      ? `${row.carbon_intensity.toFixed(0)} gCO₂/kWh`
      : null,
    total: typeof row.total_carbon === 'number' && Number.isFinite(row.total_carbon)
      ? `${row.total_carbon.toFixed(2)} kg CO₂`
      : null
  }
}

export type OverviewWeatherEffect = 'clouds' | 'fog' | 'rain' | 'snow' | 'storm'

/** Map Home Assistant weather states to the lightweight scene effect. */
export function getOverviewWeatherEffect(state: string | null): OverviewWeatherEffect | null {
  const value = state?.trim().toLowerCase() ?? ''
  if (value.includes('lightning') || value.includes('thunder')) return 'storm'
  if (value.includes('snow') || value.includes('hail')) return 'snow'
  if (value.includes('rain') || value.includes('pour')) return 'rain'
  if (value.includes('fog')) return 'fog'
  // Home Assistant's windy-variant is 'windy and cloudy'
  if (value.includes('cloud') || value === 'windy-variant') return 'clouds'
  return null
}

export type OverviewCloudCover = 'few' | 'some' | 'many'

/**
 * How much cloud to draw over the house: from the weather entity's cloud_coverage percentage where it reports one,
 * otherwise from the condition. Rain, snow, storms and fog draw their own effects, so they get none.
 */
export function getOverviewCloudCover(state: string | null, coverage: number | null | undefined): OverviewCloudCover | null {
  const effect = getOverviewWeatherEffect(state)
  if (effect !== null && effect !== 'clouds') return null
  if (typeof coverage === 'number' && Number.isFinite(coverage)) return coverage < 10 ? null : coverage < 35 ? 'few' : coverage < 70 ? 'some' : 'many'
  const value = state?.trim().toLowerCase() ?? ''
  return value.includes('partly') ? 'some' : effect === 'clouds' ? 'many' : null
}

export const OVERVIEW_PREVIEW_CONDITIONS = ['sunny', 'clear-night', 'partlycloudy', 'cloudy', 'fog', 'rainy', 'pouring', 'rainy-windy', 'snowy', 'snowy-rainy', 'hail', 'lightning', 'lightning-rainy', 'windy', 'windy-variant'] as const

export type OverviewPreview = { sun: 'live' | 'day' | 'night'; weather: string }

/** Developer preview: swap the live sun and weather for chosen ones, so each look can be checked without changing Home Assistant. */
export function applyOverviewPreview<T extends Pick<PowerFlowData, 'sun_state' | 'weather'>>(flow: T, preview: OverviewPreview): T {
  if (preview.sun === 'live' && preview.weather === 'live') return flow
  const result = { ...flow }
  if (preview.sun !== 'live') result.sun_state = preview.sun === 'day' ? 'above_horizon' : 'below_horizon'
  // The live cloud cover is dropped so the clouds follow the previewed condition
  if (preview.weather !== 'live') {
    // 'rainy-windy' isn't a Home Assistant state: it previews rain in a strong westerly, as the windy states preview wind
    const windy = preview.weather === 'rainy-windy' || preview.weather.startsWith('windy')
    result.weather = { temperature: null, temperature_unit: '°C', ...flow.weather, state: preview.weather === 'rainy-windy' ? 'rainy' : preview.weather, cloud_coverage: null, wind_speed: windy ? 50 : null, wind_speed_unit: 'km/h', wind_bearing: windy ? 270 : null }
  }
  return result
}

export interface ForecastItem {
  datetime: string
  condition: string | null
  temperature: number | null
  templow?: number | null
  precipitation?: number | null
  precipitation_probability?: number | null
  cloud_coverage?: number | null
}

export interface WeatherForecast {
  hourly: ForecastItem[]
  daily: ForecastItem[]
  temperature_unit: string
  precipitation_unit?: string
}

/**
 * Pick the Solar & Weather card's slots: six two-hourly steps from the current hour, and four days from today.
 * today is the daily entry for today's date in the plan's time zone, or null when the provider has none (its first day may be tomorrow).
 */
export function getOverviewForecast(forecast: WeatherForecast, now: Date = new Date(), timezone?: string): { hours: ForecastItem[]; days: ForecastItem[]; today: ForecastItem | null } {
  const hourAgo = now.getTime() - 3600000
  const hours = forecast.hourly.filter((item) => new Date(item.datetime).getTime() > hourAgo).filter((_, index) => index % 2 === 0).slice(0, 6)
  const firstToday = forecast.daily.findIndex((item) => planDateKey(item.datetime, timezone) === planDateKey(now, timezone))
  const days = forecast.daily.slice(Math.max(firstToday, 0), Math.max(firstToday, 0) + 4)
  return { hours, days, today: firstToday >= 0 ? forecast.daily[firstToday] : null }
}

/** A forecast temperature as a whole number of degrees. */
export function formatForecastTemperature(value: number | null | undefined): string {
  return value === null || value === undefined ? '–' : `${Math.round(value)}°`
}

/** Use the configured display name or the car's one-based position (entities count from 0, so Car 1 is car 0). */
export function formatCarName(name: string | null | undefined, index: number): string {
  return name?.trim() || `Car ${index + 1}`
}

/** Convert common charger states into the three labels used by the Overview card. */
export function formatCarStatus(status: string | null, charging: boolean): string {
  if (charging) return 'Charging'
  if (!status || ['unknown', 'unavailable', 'none'].includes(status.trim().toLowerCase())) return 'Unavailable'

  const normalised = status.trim().toLowerCase()
  if (normalised.includes('unplug') || normalised.includes('disconnect') || /\bnot[\s_-]+(?:connected|plugged)/.test(normalised)) return 'Unplugged'
  if (/\bnot[\s_-]+charging\b/.test(normalised)) return 'Not charging'
  if (normalised.includes('charg')) return 'Charging'
  if (normalised.includes('connect') || normalised.includes('plug') || normalised.includes('waiting') || normalised.includes('paused')) return 'Connected'

  return status.replace(/[_-]+/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

/** Whether any car is plugged in, for showing the car on the house. A car whose state is unknown counts as plugged in, so a missing reading never hides it. */
export function isCarPluggedIn(car: PowerFlowData['car']): boolean {
  if (car.charging) return true
  const cars: NonNullable<typeof car.cars> = car.cars?.length ? car.cars : [car]
  return cars.some(({ status, charging, plugged }) => {
    if (charging || typeof plugged === 'boolean') return charging || plugged
    // Chargers following OCPP read "Available" with no car connected
    return formatCarStatus(status, false) !== 'Unplugged' && status?.trim().toLowerCase() !== 'available'
  })
}

/** The scene to show: the one without the car while "Only display car when plugged in" is on and no car is plugged in. */
export function pickCarScene(carScene: string, noCarScene: string, onlyWhenPluggedIn: boolean, car: PowerFlowData['car'], customImages: string[]): string {
  if (!onlyWhenPluggedIn || isCarPluggedIn(car)) return carScene
  // Someone who has only uploaded the scene with the car keeps it, rather than seeing the original house while it is away
  return customImages.includes(carScene) && !customImages.includes(noCarScene) ? carScene : noCarScene
}

/** Whether a cat is sunning itself on the car: about one hour in four while it's sunny and above 10°C. */
export function isCatOnCar(sceneKey: string, weather: PowerFlowData['weather'], now: Date): boolean {
  if (!sceneKey.startsWith('day-car') || weather?.state !== 'sunny' || weather.temperature === null) return false
  if (weather.temperature <= (weather.temperature_unit.toUpperCase().includes('F') ? 50 : 10)) return false
  return rainSpread(Math.floor(now.getTime() / 3600000), 9) < 0.25
}

const WEATHER_LABELS: Record<string, string> = {
  'clear-night': 'Clear night',
  cloudy: 'Cloudy',
  exceptional: 'Exceptional weather',
  fog: 'Fog',
  hail: 'Hail',
  lightning: 'Lightning',
  'lightning-rainy': 'Lightning and rain',
  partlycloudy: 'Partly cloudy',
  pouring: 'Pouring rain',
  rainy: 'Rainy',
  snowy: 'Snowy',
  'snowy-rainy': 'Snow and rain',
  sunny: 'Sunny',
  windy: 'Windy',
  'windy-variant': 'Windy and cloudy'
}

/** Expand Home Assistant's weather condition codes into readable labels. */
export function formatWeatherStatus(status: string | null): string {
  const normalised = status?.trim().toLowerCase() ?? ''
  if (!normalised || ['unknown', 'unavailable', 'none'].includes(normalised)) return 'Unavailable'
  return WEATHER_LABELS[normalised] ?? formatOverviewStatus(status)
}

/** Make a Home Assistant state readable while preserving device-specific wording. */
export function formatOverviewStatus(status: string | null): string {
  if (!status || ['unknown', 'unavailable', 'none'].includes(status.trim().toLowerCase())) return 'Unavailable'
  return status.replace(/[_-]+/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

export type OverviewSkyBody = { elevation: number; azimuth: number }
export type OverviewMoon = OverviewSkyBody & { illumination: number; waxing: boolean }

const RAD = Math.PI / 180
const sinD = (degrees: number) => Math.sin(degrees * RAD)
const cosD = (degrees: number) => Math.cos(degrees * RAD)
const normaliseDegrees = (degrees: number) => ((degrees % 360) + 360) % 360

/**
 * Sun and moon positions from low-precision ecliptic formulas (good to about a degree, plenty for placing icons).
 * Azimuth is degrees clockwise from north; elevation is degrees above the horizon.
 */
export function getOverviewSkyBodies(latitude: number, longitude: number, date: Date): { sun: OverviewSkyBody; moon: OverviewMoon } {
  const days = date.getTime() / 86400000 - 10957.5 // days since J2000.0
  const obliquity = 23.4397
  const siderealTime = normaliseDegrees(280.16 + 360.9856235 * days + longitude)

  const toHorizon = (eclipticLongitude: number, eclipticLatitude: number): OverviewSkyBody => {
    const rightAscension = Math.atan2(sinD(eclipticLongitude) * cosD(obliquity) - Math.tan(eclipticLatitude * RAD) * sinD(obliquity), cosD(eclipticLongitude)) / RAD
    const declination = Math.asin(sinD(eclipticLatitude) * cosD(obliquity) + cosD(eclipticLatitude) * sinD(obliquity) * sinD(eclipticLongitude)) / RAD
    const hourAngle = siderealTime - rightAscension
    const elevation = Math.asin(sinD(latitude) * sinD(declination) + cosD(latitude) * cosD(declination) * cosD(hourAngle)) / RAD
    const azimuth = normaliseDegrees(Math.atan2(sinD(hourAngle), cosD(hourAngle) * sinD(latitude) - Math.tan(declination * RAD) * cosD(latitude)) / RAD + 180)
    return { elevation, azimuth }
  }

  const sunAnomaly = 357.5291 + 0.98560028 * days
  const sunLongitude = normaliseDegrees(sunAnomaly + 1.9148 * sinD(sunAnomaly) + 0.02 * sinD(2 * sunAnomaly) + 0.0003 * sinD(3 * sunAnomaly) + 102.9372 + 180)

  const moonMeanLongitude = 218.316 + 13.176396 * days
  const moonAnomaly = 134.963 + 13.064993 * days
  const moonArgument = 93.272 + 13.22935 * days
  const moonLongitude = normaliseDegrees(moonMeanLongitude + 6.289 * sinD(moonAnomaly))
  const moonLatitude = 5.128 * sinD(moonArgument)

  const elongation = normaliseDegrees(moonLongitude - sunLongitude)
  return {
    sun: toHorizon(sunLongitude, 0),
    moon: { ...toHorizon(moonLongitude, moonLatitude), illumination: (1 - cosD(elongation) * cosD(moonLatitude)) / 2, waxing: elongation < 180 },
  }
}

/**
 * Where a sun or moon sits over the house image, as percentages of its width and height.
 * East is on the left (on the right south of the equator, where the view faces north) and the
 * whole arc stays in the strip above the roof.
 */
export function getOverviewSkyPoint(body: OverviewSkyBody, latitude: number): { x: number; y: number } {
  const facing = latitude < 0 ? normaliseDegrees(body.azimuth + 180) : body.azimuth
  const across = Math.min(1, Math.max(0, (facing - 45) / 270))
  const height = Math.min(1, Math.max(0, body.elevation / 60))
  return { x: 6 + across * 88, y: 12 - height * 9 }
}

const KMH_PER_UNIT: Record<string, number> = { 'km/h': 1, mph: 1.609, 'm/s': 3.6, kn: 1.852, 'ft/s': 1.097 }

type OverviewWindWeather = Pick<NonNullable<PowerFlowData['weather']>, 'wind_speed' | 'wind_speed_unit' | 'wind_bearing'> | null

/**
 * The wind as the Overview draws it: strength runs from 0 at 15 km/h to 1 at 60 km/h, and rightward is how much
 * of it blows across the view (1 = left to right), with east on the left as for the sun (on the right south of
 * the equator). Null without a speed and bearing.
 */
export function getOverviewWind(weather: OverviewWindWeather, latitude: number): { strength: number; rightward: number } | null {
  const speed = weather?.wind_speed
  const bearing = weather?.wind_bearing
  if (typeof speed !== 'number' || typeof bearing !== 'number') return null
  const kmh = speed * (KMH_PER_UNIT[weather?.wind_speed_unit ?? 'km/h'] ?? 1)
  return { strength: Math.min(1, Math.max(0, (kmh - 15) / 45)), rightward: sinD(bearing + 180) * (latitude < 0 ? 1 : -1) }
}

/** The rain's fall angle: 90deg is straight down, leaning up to 25deg the way the wind blows. */
export function getOverviewRainAngle(weather: OverviewWindWeather, latitude: number): number {
  const wind = getOverviewWind(weather, latitude)
  return wind ? 90 - wind.rightward * wind.strength * 25 : 90
}

const RAIN_SPEED_SLOW = 0.55
const RAIN_SPEED_FAST = 0.6875
const DOWNPOUR_BOOST = 1.25

/**
 * How fast the Overview rain falls, as a fraction of the referenced CodePen's speed. It follows this hour's
 * forecast rainfall: 55% at 1 mm/h or less rising to 68.75% at 4 mm/h or more. Without a forecast amount a
 * downpour (pouring or a storm) gets the fast end and other rain the slow end. A downpour then falls 25% faster still.
 */
export function getOverviewRainSpeed(heavy: boolean, forecast: WeatherForecast | null, now: Date = new Date()): number {
  const hour = forecast?.hourly.find((item) => {
    const start = Date.parse(item.datetime)
    return start <= now.getTime() && now.getTime() < start + 3600000
  })
  const amount = hour?.precipitation
  const boost = heavy ? DOWNPOUR_BOOST : 1
  if (typeof amount !== 'number') return boost * (heavy ? RAIN_SPEED_FAST : RAIN_SPEED_SLOW)
  const mmPerHour = forecast?.precipitation_unit === 'in' ? amount * 25.4 : amount
  return boost * (RAIN_SPEED_SLOW + Math.min(1, Math.max(0, (mmPerHour - 1) / 3)) * (RAIN_SPEED_FAST - RAIN_SPEED_SLOW))
}
