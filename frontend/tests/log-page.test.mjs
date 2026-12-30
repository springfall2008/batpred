import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, settle } from './load-ts.mjs'

test('the log is loaded again in full after a gap in which it could have been rotated', async () => {
  const hooks = fakeHooks()
  const asked = []
  let now = 0, poll
  const { default: LogPage } = loadTs(new URL('../src/pages/LogPage.tsx', import.meta.url), {
    Date: { now: () => now }, URLSearchParams, Error,
    window: { setTimeout: callback => callback(), clearTimeout() {} },
    fetch: async url => { asked.push(new URL(url, 'http://predbat/').searchParams.get('since')); return { ok: true, json: async () => ({ status: 'success', total_lines: 500, returned_lines: 1, lines: [] }) } },
    mocks: { react: hooks.react, '/polling': { pollWhileVisible: callback => { poll = callback } } }
  })
  hooks.begin()
  LogPage()
  hooks.flush()
  await settle()
  now += 2000
  poll()
  await settle()
  now += 60_000
  poll()
  await settle()
  now += 2000
  poll()
  await settle()
  assert.deepEqual(asked, ['0', '498', '0', '498'])
})
