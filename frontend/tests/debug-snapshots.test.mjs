import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, settle } from './load-ts.mjs'

function setup(fetch) {
  const hooks = fakeHooks()
  const { useDebugSnapshots } = loadTs(new URL('../src/hooks/useDebugSnapshots.ts', import.meta.url), { mocks: { react: hooks.react }, fetch, AbortController, Array })
  return enabled => { hooks.begin(); const snapshots = useDebugSnapshots(enabled); hooks.flush(); return snapshots }
}

test('snapshots are listed each time the view that shows them opens, and not before', async () => {
  const urls = []
  const render = setup(async url => { urls.push(url); return { ok: true, json: async () => [{ id: `s${urls.length}`, timestamp: '2026-12-24T02:30:00+00:00' }] } })
  render(false)
  await settle()
  assert.deepEqual(urls, [])
  render(true)
  await settle()
  assert.equal(render(true)[0].id, 's1')
  assert.deepEqual(urls, ['../debug_history_list'])
  render(false)
  render(true)
  await settle()
  assert.equal(render(true)[0].id, 's2')
})

test('a failed or unexpected answer leaves the plan without snapshot links', async () => {
  for (const response of [{ ok: false, json: async () => [{ id: 'no' }] }, { ok: true, json: async () => ({ error: 'no' }) }]) {
    const render = setup(async () => response)
    render(true)
    await settle()
    assert.equal(render(true).length, 0)
  }
  const offline = setup(async () => { throw new Error('offline') })
  offline(true)
  await settle()
  assert.equal(offline(true).length, 0)
})
