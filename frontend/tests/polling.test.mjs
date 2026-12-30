import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { fakeHooks, loadTs, settle, text } from './load-ts.mjs'

function page() {
  const timers = new Map(), listeners = new Set()
  let id = 0
  const document = { hidden: false, addEventListener: (_name, listener) => listeners.add(listener), removeEventListener: (_name, listener) => listeners.delete(listener) }
  return {
    timers, listeners, document,
    window: { setInterval: callback => { timers.set(++id, callback); return id }, clearInterval: key => timers.delete(key), setTimeout: callback => { callback() }, clearTimeout() {} },
    async tick() { for (const callback of timers.values()) callback(); await settle(); await settle() },
    show(visible) { document.hidden = !visible; listeners.forEach(listener => listener()) }
  }
}

test('a poll waits while the tab is hidden, runs when it is shown, and stops cleanly', async () => {
  const fake = page()
  const { pollWhileVisible } = loadTs(new URL('../src/utils/polling.ts', import.meta.url), fake)
  let polls = 0
  const stop = pollWhileVisible(() => { polls++ }, 1000)
  await fake.tick()
  assert.equal(polls, 1)
  fake.show(false)
  await fake.tick()
  assert.equal(polls, 1)
  fake.show(true)
  assert.equal(polls, 2)
  stop()
  assert.equal(fake.timers.size + fake.listeners.size, 0)
})

test('pages that poll use it, so none keeps asking from a hidden tab', () => {
  for (const file of ['pages/ComparePage.tsx', 'pages/ComponentsPage.tsx', 'pages/LogPage.tsx', 'components/MetricsPanel.tsx', 'hooks/useThemeSettings.ts']) {
    const source = fs.readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8')
    assert.match(source, /pollWhileVisible\(/, file)
    assert.doesNotMatch(source, /setInterval\(/, file)
  }
})

test('the log asks only for new lines, and starts again after a rotation or when a full reply may have left lines out', async () => {
  const fake = page()
  const hooks = fakeHooks()
  const requests = []
  const line = (line_number, raw_message) => ({ line_number, raw_message, raw_timestamp: '', type: 'log' })
  const replies = [
    { total_lines: 101, lines: [line(40, 'old warning')] },
    { total_lines: 102, lines: [line(100, 'new warning')] },
    { total_lines: 61, lines: [] },
    { total_lines: 61, lines: [line(59, 'after rotation')] },
    { total_lines: 900, returned_lines: 200, lines: [line(898, 'newest only')] },
    { total_lines: 900, lines: [line(300, 'was missing'), line(898, 'newest')] }
  ]
  const { default: LogPage } = loadTs(new URL('../src/pages/LogPage.tsx', import.meta.url), {
    mocks: { react: hooks.react }, ...fake, URLSearchParams, Error,
    fetch: async url => { requests.push(new URL(url, 'http://predbat/ui/log').searchParams.get('since')); return { ok: true, json: async () => ({ status: 'success', returned_lines: 1, ...replies.shift() }) } }
  })
  const render = () => { hooks.begin(); const tree = LogPage(); hooks.flush(); return text(tree) }
  render()
  await settle()
  await settle()
  await fake.tick()
  assert.match(render(), /new warning.*old warning/)
  await fake.tick()
  await fake.tick()
  // Line 100 is where the entry after 101 lines goes, whatever the last matching line was
  assert.deepEqual(requests, ['0', '99', '100', '0'])
  const shown = render()
  assert.match(shown, /after rotation/)
  assert.doesNotMatch(shown, /old warning/)
  await fake.tick()
  await fake.tick()
  assert.deepEqual(requests.slice(4), ['59', '0'])
  assert.match(render(), /newest.*was missing/)
})
