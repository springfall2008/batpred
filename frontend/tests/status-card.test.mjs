import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/StatusCard.tsx', import.meta.url), 'utf8')
const module = { exports: {} }
vm.runInNewContext(ts.transpileModule(source, {
  compilerOptions: { esModuleInterop: true, jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS }
}).outputText, {
  module, exports: module.exports,
  require: (specifier) => specifier.endsWith('.css') ? {} : require(specifier)
})

test('operating-mode selector includes every backend mode and selects Control SOC only', () => {
  const constants = fs.readFileSync(new URL('../../apps/predbat/const.py', import.meta.url), 'utf8')
  const modes = JSON.parse(constants.match(/^PREDBAT_MODE_OPTIONS = (\[.*\])$/m)[1])
  const html = renderToStaticMarkup(React.createElement(module.exports.default, {
    status: 'Idle', mode: 'Control SOC only', version: 'v9.3.8', latestVersion: null,
    lastUpdated: null, configOk: true, active: true, readOnly: false, statusNotify: true
  }))
  const options = [...html.matchAll(/<option value="([^"]+)"/g)].map((match) => match[1].replaceAll('&amp;', '&'))
  assert.deepEqual(options, modes)
  assert.match(html, /<option value="Control SOC only" selected="">Control SOC only<\/option>/)
})

test('unknown and starting status are neutral rather than healthy', () => {
  for (const status of ['Unknown', 'Unavailable', 'Starting', '']) {
    const html = renderToStaticMarkup(React.createElement(module.exports.default, {
      status, mode: 'Monitor', version: '', lastUpdated: null, configOk: true,
      active: false, readOnly: true, statusNotify: true
    }))
    assert.match(html, /status-dot status-unknown/)
    assert.doesNotMatch(html, /status-dot status-ok/)
  }
})

test('dashboard switches have distinct accessible names', () => {
  const html = renderToStaticMarkup(React.createElement(module.exports.default, {
    status: 'Idle', mode: 'Monitor', version: '', lastUpdated: null, configOk: true,
    active: false, readOnly: true, statusNotify: true
  }))
  for (const label of ['Predbat Active', 'Read Only', 'Status Notify']) {
    assert.match(html, new RegExp(`<input[^>]*aria-label="${label}"`))
  }
})

test('status card top row is Mode, Config and Plan generated, with Config errors in red', () => {
  const render = (configOk) => renderToStaticMarkup(React.createElement(module.exports.default, {
    status: 'Idle', mode: 'Monitor', version: '', lastUpdated: null, configOk, active: true, readOnly: false, statusNotify: false
  }))
  const html = render(true)
  const details = html.slice(html.indexOf('status-card-details'), html.indexOf('status-card-controls'))
  assert.deepEqual([...details.matchAll(/<span>([^<]+)<\/span>/g)].map((match) => match[1]), ['Mode', 'Config', 'Plan generated'])
  assert.match(details, /<strong>OK<\/strong>/)
  assert.match(render(false), /<strong class="is-error">Error<\/strong>/)
  assert.doesNotMatch(html, /Uptime|aria-label="Debug"/)
  assert.match(html, /aria-label="Status Notify"/)
})
