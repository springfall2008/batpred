import assert from 'node:assert/strict'
import { test } from 'node:test'

import { loadTs } from './load-ts.mjs'

const { discoveryText } = loadTs(new URL('../src/components/DiscoveryFields.tsx', import.meta.url))

test('discovery values read as plain words, and anything else is left as it is', () => {
  assert.deepEqual(['no_report', 'ok', null, '', true, false, 0, 'E-1R-AGILE-24-10-01-A', 'number.ge_rate', '2026-12-08'].map(discoveryText),
    ['Not reported yet', 'OK', '—', '—', 'Yes', 'No', '0', 'E-1R-AGILE-24-10-01-A', 'number.ge_rate', '2026-12-08'])
  assert.match(discoveryText('2026-12-08T20:21:33.114785+00:00'), /^8 Dec 2026, \d\d:\d\d$|^9 Dec 2026, \d\d:\d\d$/)
})
