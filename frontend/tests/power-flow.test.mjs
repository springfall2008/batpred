import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const componentPath = fileURLToPath(new URL('../src/components/PowerFlow.tsx', import.meta.url))

function loadPowerFlow() {
  const source = fs.readFileSync(componentPath, 'utf8')
  return runTs(source, {
    console,
    require(specifier) {
      if (specifier.endsWith('.css')) return {}
      if (specifier === './InverterRefresh') return () => React.createElement('button', { 'data-refresh': true })
      if (specifier === './SimplePowerFlow') {
        return () => React.createElement('div', { 'data-view': 'simple' })
      }
      return require(specifier)
    }
  }).default
}

test('power flow always renders the basic view without a view selector', () => {
  const PowerFlow = loadPowerFlow()
  const html = renderToStaticMarkup(React.createElement(PowerFlow, { data: {} }))

  assert.match(html, /data-view="simple"/)
  assert.match(html, /data-refresh/)
  assert.doesNotMatch(html, /Detailed/)
  assert.doesNotMatch(html, /power-flow-view-toggle/)
})
