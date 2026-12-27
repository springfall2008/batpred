import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs } from './load-ts.mjs'

const loadSolarChartUtilities = () => loadTs(new URL('../src/utils/solarChart.ts', import.meta.url))

test('solar helpers build historical and forecast ranges and join forecasts at Now', () => {
  const { combineSolarForecast, getSolarChartWindow, getSolarPowerWindow, peakSolarPower, solarAccuracy, sumDailyCumulative } = loadSolarChartUtilities()
  const now = Date.parse('2026-09-18T12:00:00Z')
  const before = Date.parse('2026-09-18T11:30:00Z')
  const after = Date.parse('2026-09-18T12:30:00Z')
  const combined = combineSolarForecast(
    [{ x: before, y: 2.5 }, { x: after, y: 3 }],
    [{ x: before, y: 2.7 }, { x: after, y: 3.4 }],
    now
  )

  assert.deepEqual(Array.from(combined, (point) => ({ ...point })), [
    { x: before, y: 2.5 },
    { x: after, y: 3.4 }
  ])
  assert.equal(peakSolarPower(combined), 3.4)

  const oneDay = getSolarPowerWindow('2026-09-18T12:00:00', 1, Date.parse('2026-09-21T18:00:00'))
  const threeDays = getSolarPowerWindow('2026-09-18T12:00:00', 3, Date.parse('2026-09-19T18:00:00'))
  const sevenDays = getSolarPowerWindow('2026-09-18T12:00:00', 7, Date.parse('2026-09-21T18:00:00'))
  assert.deepEqual({ start: new Date(oneDay.start), end: new Date(oneDay.end) }, {
    start: new Date('2026-09-18T00:00:00'),
    end: new Date('2026-09-19T12:00:00')
  })
  assert.deepEqual({ start: new Date(threeDays.start), end: new Date(threeDays.end) }, {
    start: new Date('2026-09-17T00:00:00'),
    end: new Date('2026-09-20T00:00:00')
  })
  assert.equal(threeDays.forecastDays, 2)
  assert.deepEqual({ start: new Date(sevenDays.start), end: new Date(sevenDays.end) }, {
    start: new Date('2026-09-15T00:00:00'),
    end: new Date('2026-09-22T00:00:00')
  })
  assert.equal(sevenDays.forecastDays, 4)
  assert.equal((getSolarChartWindow('2026-09-18T12:00:00', 7).end - getSolarChartWindow('2026-09-18T12:00:00', 7).start) / 86400000, 7)
  assert.deepEqual({ ...solarAccuracy(8.5, 10) }, { difference: -1.5, achieved: 85 })
  assert.deepEqual({ ...solarAccuracy(null, 10) }, { difference: null, achieved: null })
  assert.equal(sumDailyCumulative([
    { x: Date.parse('2026-09-17T10:00:00Z'), y: 3 },
    { x: Date.parse('2026-09-17T18:00:00Z'), y: 8 },
    { x: Date.parse('2026-09-18T10:00:00Z'), y: 2 },
    { x: Date.parse('2026-09-18T18:00:00Z'), y: 5 }
  ]), 13)
})

test('solar days start at midnight in the plan zone, across clock changes', () => {
  const { getSolarChartWindow, getSolarPowerWindow, sumDailyCumulative } = loadSolarChartUtilities()
  const iso = window => [window.start, window.end].map(time => new Date(time).toISOString())
  // 23:30 UTC is already the 19th in Sydney (UTC+10) and still the 18th in New York (UTC-4)
  assert.deepEqual(iso(getSolarChartWindow('2026-09-18T23:30:00Z', 1, 'Australia/Sydney')), ['2026-09-18T14:00:00.000Z', '2026-09-19T14:00:00.000Z'])
  assert.deepEqual(iso(getSolarChartWindow('2026-09-18T23:30:00Z', 1, 'America/New_York')), ['2026-09-18T04:00:00.000Z', '2026-09-19T04:00:00.000Z'])
  // One day of power starts at that zone's midnight, so today's actual generation shows, and still looks 24 hours ahead
  assert.deepEqual(iso(getSolarPowerWindow('2026-09-18T23:30:00Z', 1, -Infinity, 'Australia/Sydney')), ['2026-09-18T14:00:00.000Z', '2026-09-19T23:30:00.000Z'])
  // London's clocks go back on the 25th, so that day lasts 25 hours
  assert.deepEqual(iso(getSolarChartWindow('2026-10-25T12:00:00Z', 1, 'Europe/London')), ['2026-10-24T23:00:00.000Z', '2026-10-26T00:00:00.000Z'])
  const power = getSolarPowerWindow('2026-10-25T12:00:00Z', 3, Date.parse('2026-10-26T18:00:00Z'), 'Europe/London')
  assert.deepEqual(iso(power), ['2026-10-23T23:00:00.000Z', '2026-10-27T00:00:00.000Z'])
  assert.equal(power.forecastDays, 2)
  assert.equal(getSolarPowerWindow('2026-10-25T12:00:00Z', 3, -Infinity, 'Europe/London').forecastDays, 0)
  const readings = [{ x: Date.parse('2026-09-18T13:00:00Z'), y: 8 }, { x: Date.parse('2026-09-18T15:00:00Z'), y: 3 }]
  assert.equal(sumDailyCumulative(readings, 'Australia/Sydney'), 11)
  assert.equal(sumDailyCumulative(readings, 'Europe/London'), 8)
})

test('one-day labels name the day on the power view, which spans two days, but not on the single accuracy day', () => {
  const label = view => {
    const hooks = fakeHooks()
    let config
    class Chart {
      static register() {}
      constructor(_canvas, options) { config = options }
      destroy() {}
    }
    const { default: SolarChart } = loadTs(new URL('../src/components/SolarChart.tsx', import.meta.url), {
      mocks: {
        react: { ...hooks.react, useRef: () => ({ current: {} }) },
        'chart.js': { Chart },
        '/useThemeRevision': { useThemeRevision: () => 0 },
        '/useStoredState': { useStoredState: key => [key.endsWith('range') ? 1 : view, () => {}] },
        '/chartZoom': { formatChartTimestamp: (value, options, timezone) => new Intl.DateTimeFormat('en-GB', { ...options, timeZone: timezone }).format(value) },
        '/chartNowMarker': { chartNowMarker: () => ({}) }
      },
      document: {},
      getComputedStyle: () => ({ getPropertyValue: () => '' }),
      Intl
    })
    const keys = ['actual', 'forecast_history', 'forecast_history_calibrated', 'forecast', 'forecast_low', 'forecast_high', 'forecast_calibrated', 'energy_actual', 'energy_forecast']
    hooks.begin()
    SolarChart({ data: { generated_at: '2026-12-27T15:00:00Z', series: Object.fromEntries(keys.map(key => [key, {}])) }, timezone: 'Europe/London' })
    hooks.flush()
    return config.options.scales.x.ticks.callback(Date.parse('2026-12-28T12:00:00Z'))
  }
  assert.match(label('power'), /Mon.*12:00/)
  assert.doesNotMatch(label('accuracy'), /Mon/)
})
