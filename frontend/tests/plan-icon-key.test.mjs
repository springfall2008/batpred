import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/PlanIconKey.tsx', import.meta.url), 'utf8')
const loaded = runTs(source, {
  require: (name) => name === './NordPoolIcon' ? () => React.createElement('svg', { 'data-icon': 'nord-pool' }) : name === './SnailIcon' ? () => React.createElement('svg', { 'data-icon': 'snail' }) : require(name)
})

test('plan icon key explains every symbol and includes the red warning flag', () => {
  const html = renderToStaticMarkup(React.createElement(loaded.default))
  assert.equal((html.match(/<dt>/g) ?? []).length, 39)
  assert.deepEqual([...html.matchAll(/<h3>(.*?)<\/h3>/g)].map((match) => match[1]), ['Columns', 'Colours', 'Controls', 'Actions', 'Indicators'])
  // The override menu uses the action icons, so it needs none of its own here
  assert.doesNotMatch(html, /Manual export/)
  assert.match(html, /style="color:var\(--color-charge\)"/)
  assert.match(html, /style="color:var\(--color-export\)"/)
  assert.match(html, /Freeze charge/)
  assert.match(html, /Freeze export/)
  assert.match(html, /plan-warning-flag/)
  assert.match(html, /data-icon="flag"/)
  assert.match(html, /Warning \/ error/)
  assert.match(html, /data-icon="cloud-bolt"/)
  assert.match(html, /Weather alert/)
  assert.match(html, /Nord Pool/)
  assert.match(html, /not guaranteed/)
  assert.match(html, /Estimated rate \(italic\)/)
  assert.match(html, /Rate override/)
  assert.match(html, /Rate increment/)
  assert.match(html, /Dispatch rate/)
  assert.match(html, /data-icon="snail".*Slow/)
  const page = fs.readFileSync(new URL('../src/pages/PlanPage.tsx', import.meta.url), 'utf8')
  assert.ok(page.indexOf('<PlanIconKey />') > page.indexOf('<PlanTable'))
})
