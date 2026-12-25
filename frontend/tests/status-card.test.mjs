import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/StatusCard.tsx', import.meta.url), 'utf8')
const loaded = runTs(source, {
  require: (specifier) => specifier.endsWith('.css') ? {} : require(specifier)
})

test('operating-mode selector includes every backend mode and selects Control SOC only', () => {
  const constants = fs.readFileSync(new URL('../../apps/predbat/const.py', import.meta.url), 'utf8')
  const modes = JSON.parse(constants.match(/^PREDBAT_MODE_OPTIONS = (\[.*\])$/m)[1])
  const html = renderToStaticMarkup(React.createElement(loaded.default, {
    status: 'Idle', mode: 'Control SOC only', version: 'v9.3.8', latestVersion: null,
    lastUpdated: null, configErrors: 0, active: true, readOnly: false, statusNotify: true
  }))
  const options = [...html.matchAll(/<option value="([^"]+)"/g)].map((match) => match[1].replaceAll('&amp;', '&'))
  assert.deepEqual(options, modes)
  assert.match(html, /<option value="Control SOC only" selected="">Control SOC only<\/option>/)
})

test('unknown and starting status are neutral rather than healthy', () => {
  for (const status of ['Unknown', 'Unavailable', 'Starting', '']) {
    const html = renderToStaticMarkup(React.createElement(loaded.default, {
      status, mode: 'Monitor', version: '', lastUpdated: null, configErrors: 0,
      active: false, readOnly: true, statusNotify: true
    }))
    assert.match(html, /status-dot status-unknown/)
    assert.doesNotMatch(html, /status-dot status-ok/)
  }
})

test('dashboard switches have distinct accessible names', () => {
  const html = renderToStaticMarkup(React.createElement(loaded.default, {
    status: 'Idle', mode: 'Monitor', version: '', lastUpdated: null, configErrors: 0,
    active: false, readOnly: true, statusNotify: true
  }))
  for (const label of ['Predbat Active', 'Read Only', 'Status Notify']) {
    assert.match(html, new RegExp(`<input[^>]*aria-label="${label}"`))
  }
})

test('status card top row is Mode, Config and Plan generated, with Config errors in red', () => {
  const render = (configErrors) => renderToStaticMarkup(React.createElement(loaded.default, {
    status: 'Idle', mode: 'Monitor', version: '', lastUpdated: null, configErrors, active: true, readOnly: false, statusNotify: false
  }))
  const html = render(0)
  const details = html.slice(html.indexOf('status-card-details'), html.indexOf('status-card-controls'))
  assert.deepEqual([...details.matchAll(/<span>([^<]+)<\/span>/g)].map((match) => match[1]), ['Mode', 'Config', 'Plan generated'])
  assert.match(details, /<strong>OK<\/strong>/)
  assert.match(render(1), /<a class="is-error" href=".\/config"[^>]*>1 error<\/a>/)
  assert.match(render(3), />3 errors<\/a>/)
  assert.doesNotMatch(html, /Uptime|aria-label="Debug"/)
  assert.match(html, /aria-label="Status Notify"/)
})

test('a Predbat that is not running is shown as unhealthy, unless its status already explains it', () => {
  const render = (status, running) => renderToStaticMarkup(React.createElement(loaded.default, {
    status, running, detail: 'target 80%', debug: 'why', mode: 'Monitor', version: '', lastUpdated: null, configErrors: 0,
    active: false, readOnly: false, statusNotify: false
  }))
  const unhealthy = render('Charging', false)
  assert.match(unhealthy, /status-dot status-error/)
  assert.match(unhealthy, /title="why">Charging \(unhealthy\)</)
  assert.match(unhealthy, /status-card-status-detail">target 80%</)
  assert.match(render('Charging', true), /status-dot status-ok/)
  for (const [status, health] of [['Starting', 'unknown'], ['Warn: old data', 'warning'], ['Error: no data', 'error']]) {
    const html = render(status, false)
    assert.match(html, new RegExp(`status-dot status-${health}`))
    assert.doesNotMatch(html, /unhealthy/)
  }
})

test('after a restart the old status is shown as refreshing, not unhealthy or in error', () => {
  for (const status of ['Charging', 'Error: no data']) {
    const html = renderToStaticMarkup(React.createElement(loaded.default, {
      status, running: false, refreshing: true, detail: 'target 80%', mode: 'Monitor', version: '', lastUpdated: null, configErrors: 0,
      active: false, readOnly: false, statusNotify: false
    }))
    assert.match(html, /status-dot status-unknown/)
    assert.ok(html.includes(`>${status} (refreshing)<`))
    assert.match(html, /Predbat has restarted/)
    assert.doesNotMatch(html, /unhealthy|target 80%/)
  }
})
