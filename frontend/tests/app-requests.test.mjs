import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
const source = app.match(/ {2}async function fetchJson[\s\S]*?\n {2}\}\n/)[0]

test('requests have a time limit, and still work in browsers without AbortSignal.timeout', async () => {
  for (const [AbortSignal, wanted] of [[{ timeout: ms => `limit ${ms}` }, 'limit 15000'], [{}, undefined]]) {
    let options
    const { fetchJson } = runTs(`${source}\nexport { fetchJson }`, {
      AbortSignal, REQUEST_TIMEOUT_MS: 15000, Error,
      inFlightRef: { current: { plan: 0 } }, recordFetchSuccess() {}, recordFetchFailure() {},
      fetch: async (url, init) => { options = init; return { ok: true, json: async () => 'data' } }
    })
    assert.equal(await fetchJson('plan', '../api/plan_data'), 'data')
    assert.equal(options.signal, wanted)
  }
})
