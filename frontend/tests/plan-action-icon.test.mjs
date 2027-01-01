import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const source = fs.readFileSync(new URL('../src/components/planActionIcon.tsx', import.meta.url), 'utf8')
const loaded = runTs(source, { require: createRequire(import.meta.url) })

test('plan action icons preserve the icon for every action', () => {
  const cases = {
    charge: 'bolt', 'hold-charge': 'bolt', 'freeze-charge': 'snowflake',
    'hold-export': 'pause', 'freeze-export': 'snowflake', 'hold-car': 'car',
    'hold-car-export': 'car', 'hold-iboost': 'water', 'no-charge': 'ban',
    demand: 'house', unknown: 'arrow-right'
  }
  for (const [action, icon] of Object.entries(cases)) {
    assert.match(renderToStaticMarkup(loaded.getActionIcon(action)), new RegExp(`data-icon="${icon}"`))
  }
  const exporting = renderToStaticMarkup(loaded.getActionIcon('export'))
  assert.match(exporting, /data-icon="bolt"/)
  assert.match(exporting, /data-icon="arrow-trend-up"/)
})
