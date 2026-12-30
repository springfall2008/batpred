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

function card(props) {
  return renderToStaticMarkup(React.createElement(loaded.default, {
    status: 'Idle', mode: 'Monitor', version: '', lastUpdated: null, configErrors: 0, active: true, readOnly: false, statusNotify: false, ...props
  }))
}

test('status card top row is Mode, Config and Plan generated', () => {
  const html = card({})
  const details = html.slice(html.indexOf('status-card-details'), html.indexOf('status-card-controls'))
  assert.deepEqual([...details.matchAll(/<span>([^<]+)<\/span>/g)].map((match) => match[1]), ['Mode', 'Config', 'Plan generated'])
  assert.match(details, /<strong>OK<\/strong>/)
  assert.doesNotMatch(html, /Uptime|aria-label="Debug"/)
  assert.match(html, /aria-label="Status Notify"/)
})

test('apps.yaml errors are counted in red and link to the Apps page', () => {
  assert.match(card({ configErrors: 1 }), /<strong class="is-error"><a href="\.\/apps">1 error<\/a><\/strong>/)
  assert.match(card({ configErrors: 3 }), /<strong class="is-error"><a href="\.\/apps">3 errors<\/a><\/strong>/)
})

test('a status that looks fine is flagged when Predbat is not running normally', () => {
  const html = card({ status: 'Charging', healthy: false })
  assert.match(html, /Charging \(unhealthy\)/)
  assert.match(html, /status-dot status-error/)
  assert.match(html, /href="\.\/components"/)
  assert.match(html, /href="\.\/log"/)
})

test('no unhealthy flag while running, starting, or already showing a warning or error', () => {
  for (const props of [{ healthy: true }, { healthy: null }, {}, { status: 'Starting', healthy: false }]) {
    assert.doesNotMatch(card(props), /unhealthy/)
  }
  for (const [status, health] of [['Warn: No rates', 'warning'], ['Error: Exception raised', 'error']]) {
    const html = card({ status, healthy: false })
    assert.doesNotMatch(html, /unhealthy/)
    assert.match(html, new RegExp(`status-dot status-${health}`))
  }
})

test('the status detail is shown beside the status, with the debug text as its tooltip', () => {
  const html = card({ status: 'Charging', detail: ' target 40%-80%', debug: 'line "one"' })
  assert.match(html, /<span class="status-card-status-detail">target 40%-80%<\/span>/)
  assert.match(html, /class="status-card-status-row" title="line &quot;one&quot;"/)
  assert.doesNotMatch(card({ detail: ' ', debug: '' }), /status-card-status-detail|status-row" title/)
})
