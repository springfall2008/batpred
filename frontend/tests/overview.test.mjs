import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { loadTs, runTs } from './load-ts.mjs'

const source = fs.readFileSync(new URL('../src/utils/overview.ts', import.meta.url), 'utf8')
const planSource = fs.readFileSync(new URL('../src/utils/plan.ts', import.meta.url), 'utf8')
const planModule = runTs(planSource)
const planTime = loadTs(new URL('../src/utils/planTime.ts', import.meta.url))

const { applyOverviewPreview, getOverviewCloudCover, getOverviewSkyBodies, getOverviewSkyPoint, getOverviewRainAngle, getOverviewRainSpeed, getOverviewWind, formatCarName, formatCarStatus, formatOverviewAction, formatWeatherStatus, getOverviewActions, getOverviewCarbonValues, getOverviewPowerTone, getOverviewForecast, getOverviewSceneKey, getOverviewWeatherEffect, isCarPluggedIn, isCatOnCar, mapOverviewImagePoint, pickCarScene } = runTs(source, {
  require(specifier) {
    if (specifier === './planTime') return planTime
    if (specifier === './plan') return planModule
    throw new Error(`Unexpected module: ${specifier}`)
  }
})

test('car names fall back to each car position when empty or missing', () => {
  assert.equal(formatCarName('  Family car  ', 0), 'Family car')
  assert.equal(formatCarName('', 1), 'Car 2')
  assert.equal(formatCarName('  ', 2), 'Car 3')
  assert.equal(formatCarName(undefined, 3), 'Car 4')
})

test('the car counts as plugged in unless every car is known to be unplugged', () => {
  const car = (overrides, ...cars) => ({ charging: false, status: null, cars: cars.map(entry => ({ status: null, charging: null, plugged: null, ...entry })), ...overrides })
  for (const status of ['unplugged', 'EV Disconnected', 'not_connected', 'Available']) assert.equal(isCarPluggedIn(car({}, { status })), false, status)
  for (const status of ['EV Connected', 'charging', 'Finished', 'Not planned', 'unavailable', null]) assert.equal(isCarPluggedIn(car({}, { status })), true, String(status))
  // The plug sensor beats the status text, and charging beats both
  assert.equal(isCarPluggedIn(car({}, { status: 'Connected', plugged: false })), false)
  assert.equal(isCarPluggedIn(car({}, { status: 'Unplugged', plugged: true })), true)
  assert.equal(isCarPluggedIn(car({}, { plugged: false, charging: true })), true)
  assert.equal(isCarPluggedIn(car({ charging: true }, { plugged: false })), true)
  // Any car will do, and before the first fetch there are no per-car readings
  assert.equal(isCarPluggedIn(car({}, { plugged: false }, { plugged: true })), true)
  assert.equal(isCarPluggedIn(car({}, { plugged: false }, { status: 'unplugged' })), false)
  assert.equal(isCarPluggedIn(car({ status: 'unplugged' })), false)
})

test('the car leaves the house only when the option is on, it is unplugged, and that does not lose a custom image', () => {
  const pick = (enabled, plugged, images = []) => pickCarScene('day-car', 'day-house', enabled, { charging: false, status: null, cars: [{ status: null, plugged }] }, images)
  assert.equal(pick(false, false), 'day-car')
  assert.equal(pick(true, true), 'day-car')
  assert.equal(pick(true, false), 'day-house')
  assert.equal(pick(true, false, ['day-car']), 'day-car')
  assert.equal(pick(true, false, ['day-car', 'day-house']), 'day-house')
})

test('scene selection covers day, night, car and heat pump combinations', () => {
  assert.equal(getOverviewSceneKey('above_horizon', false, false), 'day-house')
  assert.equal(getOverviewSceneKey('below_horizon', true, false), 'night-car')
  assert.equal(getOverviewSceneKey('above_horizon', false, true), 'day-heat-pump')
  assert.equal(getOverviewSceneKey('below_horizon', true, true), 'night-car-heat-pump')
  assert.equal(getOverviewSceneKey('above_horizon', false, false, true), 'day-house-snow')
  assert.equal(getOverviewSceneKey('below_horizon', true, false, true), 'night-car-snow')
  assert.equal(getOverviewSceneKey('above_horizon', false, true, true), 'day-heat-pump-snow')
  assert.equal(getOverviewSceneKey('below_horizon', true, true, true), 'night-car-heat-pump-snow')
})

test('house attachment points stay aligned when the scene is resized and centred', () => {
  const imagePoint = { x: 750, y: 600 }
  const imageSize = { x: 1500, y: 1200 }
  const stageViewBox = { x: 1400, y: 860 }

  const wide = mapOverviewImagePoint(
    imagePoint,
    imageSize,
    { x: 350, y: 100, width: 1000, height: 800 },
    { x: 100, y: 40, width: 1500, height: 900 },
    stageViewBox
  )
  const narrow = mapOverviewImagePoint(
    imagePoint,
    imageSize,
    { x: 250, y: 80, width: 600, height: 480 },
    { x: 100, y: 20, width: 900, height: 600 },
    stageViewBox
  )

  assert.deepEqual({ x: Math.round(wide.x), y: Math.round(wide.y) }, { x: 700, y: 440 })
  assert.deepEqual({ x: Math.round(narrow.x), y: Math.round(narrow.y) }, { x: 700, y: 430 })
})

test('plan actions include the next window and its final target', () => {
  const rows = [
    { time: '2026-10-03T09:00:00Z', state: 'Demand', state_target: '' },
    { time: '2026-10-03T09:30:00Z', state: 'Demand', state_target: '' },
    { time: '2026-10-03T10:00:00Z', state: 'Chrg', state_target: '12' },
    { time: '2026-10-03T10:30:00Z', state: 'Chrg', state_target: '17' },
    { time: '2026-10-03T11:00:00Z', state: 'HoldChrg', state_target: '17' }
  ]
  const actions = getOverviewActions(rows, new Date('2026-10-03T09:40:00Z'))
  assert.equal(actions.current.label, 'Demand')
  assert.equal(actions.next.label, 'Charge')
  assert.equal(actions.next.startsAt, '2026-10-03T10:00:00Z')
  assert.equal(actions.next.endsAt, '2026-10-03T11:00:00Z')
  assert.equal(actions.next.limit, 17)
})

test('current charging action includes its final charge target', () => {
  const rows = [
    { time: '2026-10-03T09:00:00Z', state: 'Chrg', state_target: '12' },
    { time: '2026-10-03T09:30:00Z', state: 'Chrg', state_target: '17' },
    { time: '2026-10-03T10:00:00Z', state: 'Demand', state_target: '' }
  ]
  const actions = getOverviewActions(rows, new Date('2026-10-03T09:10:00Z'))
  assert.equal(actions.current.label, 'Charge')
  assert.equal(actions.current.limit, 17)
})

test('car-hold reasons take precedence over a raw Demand state', () => {
  const rows = [
    { time: '2026-10-03T09:00:00Z', state: 'Demand', state_target: '', reasons: [{ code: 'hold_for_car', params: {} }] },
    { time: '2026-10-03T09:30:00Z', state: 'Demand', state_target: '', reasons: [] }
  ]
  const actions = getOverviewActions(rows, new Date('2026-10-03T09:10:00Z'))

  assert.equal(actions.current.label, 'Hold for Car')
  assert.equal(actions.next.label, 'Demand')
})

test('a car hold before export remains visible in overview actions', () => {
  const rows = [
    { time: '2026-10-03T09:00:00Z', state: 'Exp', state_target: '', reasons: [{ code: 'hold_for_car_before_export', params: {} }] },
    { time: '2026-10-03T09:30:00Z', state: 'Demand', state_target: '', reasons: [] }
  ]
  const actions = getOverviewActions(rows, new Date('2026-10-03T09:10:00Z'))

  assert.equal(actions.current.label, 'Hold for Car → Export')
  assert.equal(actions.next.label, 'Demand')
})

test('zero-watt overview headlines use the muted tone', () => {
  assert.equal(getOverviewPowerTone(0, 'is-solar'), 'is-muted')
  assert.equal(getOverviewPowerTone(0.49, 'is-charge'), 'is-muted')
  assert.equal(getOverviewPowerTone(1, 'is-home'), 'is-home')
})

test('grid carbon values are formatted only when carbon reporting is enabled', () => {
  const row = { carbon_intensity: 184.6, total_carbon: 8.123 }
  assert.deepEqual(
    { ...getOverviewCarbonValues(true, row) },
    { intensity: '185 gCO₂/kWh', total: '8.12 kg CO₂' }
  )
  assert.deepEqual(
    { ...getOverviewCarbonValues(false, row) },
    { intensity: null, total: null }
  )
})

test('Home Assistant weather states select a restrained scene effect', () => {
  assert.equal(getOverviewWeatherEffect('lightning-rainy'), 'storm')
  assert.equal(getOverviewWeatherEffect('snowy-rainy'), 'snow')
  assert.equal(getOverviewWeatherEffect('pouring'), 'rain')
  assert.equal(getOverviewWeatherEffect('partlycloudy'), 'clouds')
  assert.equal(getOverviewWeatherEffect('fog'), 'fog')
  assert.equal(getOverviewWeatherEffect('sunny'), null)
})

test('Home Assistant weather condition codes are expanded into readable labels', () => {
  assert.equal(formatWeatherStatus('partlycloudy'), 'Partly cloudy')
  assert.equal(formatWeatherStatus('clear-night'), 'Clear night')
  assert.equal(formatWeatherStatus('lightning-rainy'), 'Lightning and rain')
  assert.equal(formatWeatherStatus('windy-variant'), 'Windy and cloudy')
  assert.equal(formatWeatherStatus('custom_weather_state'), 'Custom Weather State')
})

test('charger and Predbat states are expanded into readable labels', () => {
  assert.equal(formatCarStatus('EV connected', false), 'Connected')
  assert.equal(formatCarStatus('disconnected', false), 'Unplugged')
  assert.equal(formatCarStatus('not_charging', false), 'Not charging')
  assert.equal(formatCarStatus('not_connected', false), 'Unplugged')
  assert.equal(formatCarStatus('Not plugged in', false), 'Unplugged')
  assert.equal(formatCarStatus('Connected', true), 'Charging')
  assert.equal(formatCarStatus('waiting_for_charge', true), 'Charging')
  assert.equal(formatOverviewAction('Hold for car'), 'Hold for Car')
})

test('Solar & Weather card picks two-hourly slots from now and four days from today', () => {
  const hourly = Array.from({ length: 24 }, (_, hour) => ({ datetime: new Date(2026, 11, 16, hour).toISOString(), condition: 'rainy', temperature: hour }))
  const daily = Array.from({ length: 7 }, (_, day) => ({ datetime: new Date(2026, 11, 15 + day, 12).toISOString(), condition: 'cloudy', temperature: 10, templow: 4 }))
  const { hours, days } = getOverviewForecast({ hourly, daily, temperature_unit: '°C' }, new Date(2026, 11, 16, 9, 40))
  assert.deepEqual(hours.map((item) => item.temperature), [9, 11, 13, 15, 17, 19])
  // Yesterday's entry, which some providers keep until midnight UTC, is skipped
  assert.deepEqual(days.map((item) => new Date(item.datetime).getDate()), [16, 17, 18, 19])

  // A provider whose daily forecast starts tomorrow has no entry for today, so nothing is labelled Today
  const fromTomorrow = getOverviewForecast({ hourly: [], daily: daily.filter((item) => new Date(item.datetime).getDate() > 16), temperature_unit: '°C' }, new Date(2026, 11, 16, 9, 40))
  assert.equal(fromTomorrow.today, null)
  assert.equal(new Date(fromTomorrow.days[0].datetime).getDate(), 17)
  assert.equal(getOverviewForecast({ hourly, daily, temperature_unit: '°C' }, new Date(2026, 11, 16, 9, 40)).today, days[0])

  // Today follows the plan's zone: at 23:30 UTC it is already the 17th in Sydney
  const utcDaily = [15, 16, 17].map((day) => ({ datetime: `2026-12-${day}T12:00:00Z`, condition: 'cloudy', temperature: 10 }))
  assert.equal(getOverviewForecast({ hourly: [], daily: utcDaily, temperature_unit: '' }, new Date('2026-12-16T23:30:00Z'), 'Australia/Sydney').today, utcDaily[2])
  assert.equal(getOverviewForecast({ hourly: [], daily: utcDaily, temperature_unit: '' }, new Date('2026-12-16T12:30:00Z'), 'Australia/Sydney').today, utcDaily[1])

  const empty = getOverviewForecast({ hourly: [], daily: [], temperature_unit: '' }, new Date(2026, 11, 16, 9, 40))
  assert.equal(empty.hours.length + empty.days.length, 0)
})

test('developer preview swaps the sun and weather only when asked', () => {
  const live = { sun_state: 'below_horizon', weather: { state: 'cloudy', temperature: 4, temperature_unit: '°C' } }
  assert.equal(applyOverviewPreview(live, { sun: 'live', weather: 'live' }), live)
  const day = applyOverviewPreview(live, { sun: 'day', weather: 'hail' })
  assert.deepEqual([day.sun_state, day.weather.state, day.weather.temperature], ['above_horizon', 'hail', 4])
  assert.equal(live.weather.state, 'cloudy')
  assert.equal(applyOverviewPreview({ ...live, weather: null }, { sun: 'night', weather: 'fog' }).weather.state, 'fog')
})

test('clouds follow the reported cover, falling back to the condition', () => {
  assert.deepEqual([5, 20, 50, 90].map((cover) => getOverviewCloudCover('sunny', cover)), [null, 'few', 'some', 'many'])
  assert.equal(getOverviewCloudCover('cloudy', null), 'many')
  assert.equal(getOverviewCloudCover('windy-variant', null), 'many')
  assert.equal(getOverviewCloudCover('windy', null), null)
  assert.equal(getOverviewCloudCover('partlycloudy', undefined), 'some')
  assert.equal(getOverviewCloudCover('sunny', null), null)
  // Rain and snow draw their own effects
  assert.equal(getOverviewCloudCover('rainy', 100), null)
})

test('sun and moon positions follow the date and place', () => {
  const noon = getOverviewSkyBodies(51.5, 0, new Date('2026-06-21T12:00:00Z')).sun
  assert.ok(Math.abs(noon.elevation - 62) < 1.5 && Math.abs(noon.azimuth - 180) < 3, JSON.stringify(noon))
  const morning = getOverviewSkyBodies(51.5, 0, new Date('2026-12-21T09:00:00Z')).sun
  assert.ok(morning.azimuth > 120 && morning.azimuth < 150 && morning.elevation > 3 && morning.elevation < 10, JSON.stringify(morning))
  assert.ok(getOverviewSkyBodies(51.5, 0, new Date('2026-12-21T00:00:00Z')).sun.elevation < -50)
  // Full moon 24 December 2026, new moon 9 December 2026
  const full = getOverviewSkyBodies(51.5, 0, new Date('2026-12-24T01:00:00Z')).moon
  assert.ok(full.illumination > 0.97 && full.elevation > 40, JSON.stringify(full))
  const fresh = getOverviewSkyBodies(51.5, 0, new Date('2026-12-09T12:00:00Z')).moon
  assert.ok(fresh.illumination < 0.03, JSON.stringify(fresh))
  assert.equal(getOverviewSkyBodies(51.5, 0, new Date('2026-12-15T18:00:00Z')).moon.waxing, true)
})

test('sky points rise from the image edges towards the top, mirrored south of the equator', () => {
  assert.deepEqual({ ...getOverviewSkyPoint({ azimuth: 180, elevation: 60 }, 51.5) }, { x: 50, y: 3 })
  assert.deepEqual({ ...getOverviewSkyPoint({ azimuth: 45, elevation: -5 }, 51.5) }, { x: 6, y: 12 })
  assert.ok(getOverviewSkyPoint({ azimuth: 90, elevation: 10 }, -33.9).x > 75)
})

test('rain leans with the wind, the way it blows', () => {
  assert.equal(getOverviewRainAngle(null, 51.5), 90)
  assert.equal(getOverviewRainAngle({ wind_speed: 10, wind_speed_unit: 'km/h', wind_bearing: 270 }, 51.5), 90)
  // A strong westerly blows towards the east, which is on the left in the northern hemisphere
  assert.equal(getOverviewRainAngle({ wind_speed: 60, wind_speed_unit: 'km/h', wind_bearing: 270 }, 51.5), 115)
  assert.equal(getOverviewRainAngle({ wind_speed: 60, wind_speed_unit: 'km/h', wind_bearing: 270 }, -33.9), 65)
  assert.ok(Math.abs(getOverviewRainAngle({ wind_speed: 20, wind_speed_unit: 'm/s', wind_bearing: 90 }, 51.5) - 65) < 0.001)
  // Wind along the line of sight doesn't lean the rain
  assert.ok(Math.abs(getOverviewRainAngle({ wind_speed: 60, wind_speed_unit: 'km/h', wind_bearing: 0 }, 51.5) - 90) < 0.001)
})

test('rain speed follows this hour\'s forecast rainfall', () => {
  const SLOW = 0.55
  const FAST = 0.6875
  const now = new Date('2026-12-20T21:20:00Z')
  const forecast = (precipitation, precipitation_unit = 'mm') => ({ hourly: [{ datetime: '2026-12-20T20:00:00Z', condition: 'rainy', temperature: 6, precipitation: 9 }, { datetime: '2026-12-20T21:00:00Z', condition: 'rainy', temperature: 6, precipitation }], daily: [], temperature_unit: '°C', precipitation_unit })
  assert.equal(getOverviewRainSpeed(false, null, now), SLOW)
  assert.equal(getOverviewRainSpeed(true, null, now), 1.25 * FAST)
  assert.equal(getOverviewRainSpeed(true, forecast(0.4), now), 1.25 * SLOW)
  assert.ok(Math.abs(getOverviewRainSpeed(false, forecast(2.5), now) - (SLOW + FAST) / 2) < 1e-9)
  assert.equal(getOverviewRainSpeed(false, forecast(12), now), FAST)
  assert.equal(getOverviewRainSpeed(false, forecast(0.2, 'in'), now), FAST)
  // No amount for this hour falls back to the condition
  assert.equal(getOverviewRainSpeed(true, forecast(null), now), 1.25 * FAST)
})

test('wind strength grows from 15 to 60 km/h and keeps its direction across the view', () => {
  assert.equal(getOverviewWind({ wind_speed: null, wind_speed_unit: 'km/h', wind_bearing: 270 }, 51.5), null)
  const calm = getOverviewWind({ wind_speed: 10, wind_speed_unit: 'km/h', wind_bearing: 270 }, 51.5)
  assert.equal(calm.strength, 0)
  const gale = getOverviewWind({ wind_speed: 50, wind_speed_unit: 'mph', wind_bearing: 270 }, 51.5)
  assert.equal(gale.strength, 1)
  // A westerly blows towards the east, on the left in the northern hemisphere
  assert.ok(gale.rightward < -0.99)
})

test('the cat sits on the car for some of the sunny, warm hours and no others', () => {
  const hours = (scene, weather) => Array.from({ length: 1000 }, (_, hour) => new Date(Date.UTC(2026, 5, 1, hour))).filter((now) => isCatOnCar(scene, weather, now)).length
  const sunny = { state: 'sunny', temperature: 18, temperature_unit: '°C' }
  for (const scene of ['day-car', 'day-car-heat-pump']) assert.ok(hours(scene, sunny) > 180 && hours(scene, sunny) < 320)
  for (const scene of ['day-house', 'night-car']) assert.equal(hours(scene, sunny), 0)
  for (const change of [{ state: 'partlycloudy' }, { temperature: 10 }, { temperature: null }, { temperature: 50, temperature_unit: '°F' }]) assert.equal(hours('day-car', { ...sunny, ...change }), 0)
  assert.ok(hours('day-car', { ...sunny, temperature: 51, temperature_unit: '°F' }) > 0)
  assert.equal(hours('day-car', null), 0)
})
