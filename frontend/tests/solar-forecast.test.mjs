import assert from 'node:assert/strict'
import { test } from 'node:test'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { fakeHooks, loadTs, settle } from './load-ts.mjs'

const totals = (total, total10, total90, totalCL) => ({ total, total10, total90, totalCL })
const slot = (period_start, power) => ({ period_start, pv_estimate: power + 0.1, pv_estimate10: power - 0.2, pv_estimate90: power + 0.5, pv_estimateCL: power })
const day = (offset, date, forecast) => ({ entity_id: `sensor.predbat_pv_d${offset}`, offset, date, ...totals(forecast + 1, forecast - 2, forecast + 3, forecast), slots: [{ ...slot(`${date}T00:00:00+0000`, 0), pv_estimate: 0, pv_estimate10: 0, pv_estimate90: 0 }, slot(`${date}T12:00:00+0000`, 1.5)] })
const forecast = {
  calibrated: true,
  measured: true,
  days: [
    { ...day(0, '2026-12-27', 12.1), so_far: totals(6.5, 4, 8, 5.8), now: totals(1.6, 1.3, 2, 1.5), hours: [{ start: '2026-12-27T11:00:00+00:00', forecast: 1.2, generated: 1.3 }, { start: '2026-12-27T12:00:00+00:00', forecast: 1.5, generated: null }] },
    day(1, '2026-12-28', 9.8), day(2, '2026-12-29', 4.2), day(3, '2026-12-30', 7), day(4, '2026-12-31', 8)
  ]
}

const weatherItem = (datetime, extra) => ({ datetime, condition: 'rainy', temperature: 8.6, precipitation_probability: 60, ...extra })
const weather = {
  hourly: [weatherItem('2026-12-27T12:00:00+00:00', { cloud_coverage: 85 })],
  daily: [weatherItem('2026-12-28T12:00:00+00:00', { condition: 'sunny', temperature: 11, templow: 3, precipitation: 0.4, precipitation_probability: 10 })],
  temperature_unit: '°C', precipitation_unit: 'mm'
}

/** Render the Dashboard card, or the page, once its forecast has loaded, and return its text and markup. */
async function render(source, { data = forecast, ok = true, generated = 6.2, showWeather = false } = {}) {
  const hooks = fakeHooks()
  const requests = []
  const { default: Solar } = loadTs(new URL(source, import.meta.url), {
    mocks: {
      react: { ...React, ...hooks.react },
      '/polling': { pollWhileVisible: () => () => {} },
      '/useOverviewOptions': { useOverviewOptions: () => ({ detailedWeather: { enabled: showWeather } }) }
    },
    window: { setInterval: () => 1, clearInterval() {} },
    fetch: async url => { requests.push(url); return { ok, status: 500, json: async () => url.endsWith('weather_forecast') ? weather : data } }, Intl
  })
  const draw = () => { hooks.begin(); const tree = Solar({ generatedToday: generated, timezone: 'Europe/London' }); hooks.flush(); return tree }
  draw()
  await settle()
  const tree = draw()
  const html = tree ? renderToStaticMarkup(tree) : ''
  return { html, requests, text: html.replace(/<!-- -->/g, '').replace(/<[^>]+>/g, '|').replace(/\|+/g, '|') }
}
const renderCard = options => render('../src/components/SolarForecastCard.tsx', options)
const renderPage = options => render('../src/pages/SolarPage.tsx', options)

test('today shows generation against the forecast, and the next three days their forecast', async () => {
  const { text } = await renderCard()
  assert.match(text, /Generated today\|6\.2 kWh\|of 12\.1 kWh forecast\|0\.4 kWh above forecast so far/)
  assert.match(text, /Tomorrow\|9\.8 kWh\|Low 7\.8 · High 12\.8 kWh/)
  assert.match(text, /Tuesday\|4\.2 kWh/)
  assert.match(text, /Wednesday\|7\.0 kWh/)
  assert.doesNotMatch(text, /Thursday/)
})

test('generation behind the forecast, or level with it, says so', async () => {
  assert.match((await renderCard({ generated: 3 })).text, /2\.8 kWh below forecast so far/)
  assert.match((await renderCard({ generated: 5.82 })).text, /On forecast so far/)
})

test('without a generation sensor today shows its forecast, not zero generated', async () => {
  const { text } = await renderCard({ data: { ...forecast, measured: false }, generated: 0 })
  assert.match(text, /\|Today\|12\.1 kWh/)
  assert.doesNotMatch(text, /Generated|below/)
})

test('without calibration the uncalibrated forecast is used', async () => {
  const { text } = await renderPage({ data: { ...forecast, calibrated: false } })
  assert.match(text, /of 13\.1 kWh forecast\|0\.3 kWh below/)
  assert.match(text, /Figure\|Forecast\|Low \(10%\)\|High \(90%\)\|Calibrated\|Total \(kWh\)\|13\.10\|/)
})

test('the card links to the page', async () => {
  assert.match((await renderCard()).html, /href="\.\/solar"/)
})

test('the page shows the summary, then every day and figure', async () => {
  const { html, text, requests } = await renderPage()
  assert.match(text, /Summary\|Generated today\|6\.2 kWh/)
  assert.doesNotMatch(html, /href="\.\/solar"/)
  assert.match(text, /Today \|Sunday,? 27 December/)
  assert.match(text, /Figure\|Forecast\|Low \(10%\)\|High \(90%\)\|Uncalibrated\|Total \(kWh\)\|12\.10\|10\.10\|15\.10\|13\.10/)
  assert.match(text, /Expected by now \(kWh\)\|5\.80\|/)
  assert.match(text, /Still to come \(kWh\)\|6\.30\|/)
  assert.match(text, /Peak power \(kW\)\|1\.50\|1\.30\|2\.00\|1\.60/)
  assert.match(text, /\|12:00\|1\.50\|1\.30\|2\.00\|1\.60/)
  assert.doesNotMatch(text, /\|00:00\|/)
  assert.match(text, /Thursday \|31 December\|/)
  assert.equal(html.match(/Expected by now/g).length, 1, 'only today is split at the present time')
  assert.match(html, /href="\.\/entity\?entity_id=sensor\.predbat_pv_d1"/)
  assert.doesNotMatch(text, /Weather\|/)
  assert.deepEqual(requests, ['../api/solar_forecast'])
})

test('the weather joins the days and hours it covers once it is turned on', async () => {
  const { html, text } = await renderPage({ showWeather: true })
  assert.match(text, /Tomorrow \|Monday,? 28 December\|Forecast history \|Sunny\|High 11° · Low 3°\|10% chance of rain\|0\.4 mm of rain or snow\|/)
  assert.match(text, /\|12:00\|1\.50\|1\.30\|2\.00\|1\.60\|[^0-9]*9°\|60%/)
  assert.equal(html.match(/>Weather</g).length, 1, 'a day beyond the hourly forecast has no weather column')
  assert.doesNotMatch(text, /Add the weather forecast/)
})

test('a home without a solar forecast has no card, and a failed load says so', async () => {
  const none = { data: { ...forecast, days: [] } }
  assert.equal((await renderCard(none)).html, '')
  assert.match((await renderPage(none)).text, /Predbat has no solar forecast/)
  assert.match((await renderCard({ ok: false })).text, /The solar forecast is unavailable/)
  assert.match((await renderPage({ ok: false })).text, /The solar forecast is unavailable\. Trying again every minute/)
})

test("today has a graph by the hour with the weather below it, and every day's slots start closed", async () => {
  const { html, text } = await renderPage({ showWeather: true })
  assert.equal(html.match(/<canvas[^>]*role="img"/g).length, 1)
  assert.match(text, /Forecast\|Generated\|View solar chart/)
  assert.match(text, /Generated so far: \|6\.20 kWh\|Figure/)
  assert.match(text, /Power through the day, 12:00–00:00, peak 12:00/)
  assert.match(text, /Time\|11:00\|12:00\|Solar kW\|1\.30\|1\.50\|Forecast \(kW\)\|1\.20\|1\.50\|Generated \(kW\)\|1\.30\|—\|Sky\|Rainy\|Temp\|9°\|Cloud\|85%\|Rain\|60%/)
  assert.doesNotMatch(html, /<details open/)

  const { text: plain } = await renderPage()
  assert.match(plain, /Time\|11:00\|12:00\|/)
  assert.doesNotMatch(plain, /Sky/)
})

test('the graph marks the present hour, and only while the sun is up', async () => {
  const hour = 3_600_000
  const from = Math.floor(Date.now() / hour) * hour
  const withHours = (...ages) => ({ ...forecast, days: [{ ...forecast.days[0], hours: ages.map(age => ({ start: new Date(from + age * hour).toISOString(), forecast: 1, generated: null })) }] })
  const { html } = await renderPage({ data: withHours(-1, 0, 1) })
  assert.equal(html.match(/aria-current="time"/g).length, 1)
  assert.match(html, /--solar-hour:1;/)
  assert.match(html, />Now</)
  const generating = withHours(-1, 0, 1)
  generating.days[0].hours[0].generated = 0.8
  generating.days[0].hours[1].generated = 0.9
  assert.match((await renderPage({ data: generating })).text, /Solar kW\|0\.80\|0\.90\| \/ \|1\.00\|1\.00\|/)
  assert.doesNotMatch((await renderPage({ data: withHours(-3, -2) })).html, /aria-current|>Now</)
})

test('the page explains its columns for either forecast', async () => {
  assert.match((await renderPage()).text, /between Low and High on most days\. Uncalibrated is/)
  assert.match((await renderPage({ data: { ...forecast, calibrated: false } })).text, /on most days\. Calibrated is/)
})

test('the solar chart link leaves Solar as the chart the Charts page opens on', () => {
  const stored = {}
  const { default: SolarDayChart } = loadTs(new URL('../src/components/SolarDayChart.tsx', import.meta.url), {
    mocks: { react: { ...React, ...fakeHooks().react }, '/useThemeRevision': { useThemeRevision: () => 0 } },
    localStorage: { setItem: (key, value) => { stored[key] = value } }, Intl
  })
  const find = node => Array.isArray(node) ? node.map(find).find(Boolean) : node?.props?.href === './charts' ? node : node?.props && find(node.props.children)
  find(SolarDayChart({ hours: [], measured: true, weather: null })).props.onClick()
  assert.deepEqual(stored, { 'predbat-chart-selected': 'solar' })
})

test('an hour without a weather condition shows a dash, not a sun', () => {
  const { default: WeatherIcon } = loadTs(new URL('../src/components/WeatherIcon.tsx', import.meta.url))
  assert.equal(WeatherIcon({ condition: null }), '–')
})

test('a forecast that misses the morning makes no claim about what was expected by now', async () => {
  const [today, ...rest] = forecast.days
  const data = { ...forecast, days: [{ ...today, so_far: undefined }, ...rest] }
  const { text: card } = await renderCard({ data })
  assert.match(card, /of 12\.1 kWh forecast\|Tomorrow/)
  const { text: page } = await renderPage({ data })
  assert.doesNotMatch(page, /Expected by now|Still to come/)
  assert.match(page, /Power now \(kW\)\|1\.50/)
})
