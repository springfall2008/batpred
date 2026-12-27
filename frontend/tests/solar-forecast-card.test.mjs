import assert from 'node:assert/strict'
import { test } from 'node:test'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { fakeHooks, loadTs, nodes, settle } from './load-ts.mjs'

const totals = (total, total10, total90, totalCL) => ({ total, total10, total90, totalCL })
const slot = (period_start, power) => ({ period_start, pv_estimate: power + 0.1, pv_estimate10: power - 0.2, pv_estimate90: power + 0.5, pv_estimateCL: power })
const day = (offset, date, forecast) => ({ entity_id: `sensor.predbat_pv_d${offset}`, offset, date, ...totals(forecast + 1, forecast - 2, forecast + 3, forecast), slots: [{ ...slot(`${date}T00:00:00+0000`, 0), pv_estimate: 0, pv_estimate10: 0, pv_estimate90: 0 }, slot(`${date}T12:00:00+0000`, 1.5)] })
const forecast = {
  calibrated: true,
  measured: true,
  days: [
    { ...day(0, '2026-12-27', 12.1), so_far: totals(6.5, 4, 8, 5.8), now: totals(1.6, 1.3, 2, 1.5) },
    day(1, '2026-12-28', 9.8), day(2, '2026-12-29', 4.2), day(3, '2026-12-30', 7), day(4, '2026-12-31', 8)
  ]
}

/** Render the card once its forecast has loaded, optionally pressing the plus button, and return the page text and the markup. */
async function renderCard({ data = forecast, ok = true, generated = 6.2, expand = false } = {}) {
  const hooks = fakeHooks()
  const { default: SolarForecastCard } = loadTs(new URL('../src/components/SolarForecastCard.tsx', import.meta.url), {
    mocks: { react: { ...React, ...hooks.react }, '/polling': { pollWhileVisible: () => () => {} } },
    fetch: async () => ({ ok, status: 500, json: async () => data }), Intl
  })
  const render = () => { hooks.begin(); const tree = SolarForecastCard({ generatedToday: generated, timezone: 'Europe/London' }); hooks.flush(); return tree }
  render()
  await settle()
  let tree = render()
  if (expand) {
    nodes(tree).find(node => node.props?.['aria-expanded'] === false).props.onClick()
    tree = render()
  }
  const html = tree ? renderToStaticMarkup(tree) : ''
  return { html, text: html.replace(/<[^>]+>/g, '|').replace(/\|+/g, '|') }
}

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
  const { text } = await renderCard({ data: { ...forecast, calibrated: false }, expand: true })
  assert.match(text, /of 13\.1 kWh forecast\|0\.3 kWh below/)
  assert.match(text, /Day\|Forecast\|Low \(10%\)\|High \(90%\)\|Calibrated\|/)
})

test('the plus button shows every day and figure', async () => {
  const { html, text } = await renderCard({ expand: true })
  assert.match(html, /aria-expanded="true"/)
  assert.match(text, /Day\|Forecast\|Low \(10%\)\|High \(90%\)\|Uncalibrated\|/)
  assert.match(text, /Thursday\|8\.00\|6\.00\|11\.00\|9\.00/)
  assert.match(text, /Expected by now \(kWh\)\|5\.80\|/)
  assert.match(text, /Still to come \(kWh\)\|6\.30\|/)
  assert.match(text, /\|12:00\|1\.50\|1\.30\|2\.00\|1\.60/)
  assert.doesNotMatch(text, /\|00:00\|/)
  assert.match(html, /href="\.\/entity\?entity_id=sensor\.predbat_pv_d1"/)
})

test('a home without a solar forecast has no card, and a failed load says so', async () => {
  assert.equal((await renderCard({ data: { ...forecast, days: [] } })).html, '')
  assert.match((await renderCard({ ok: false })).text, /The solar forecast is unavailable/)
})
