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

test('the level buttons combine, and All clears them', async () => {
  const hooks = fakeHooks()
  const asked = []
  const { default: LogPage } = loadTs(new URL('../src/pages/LogPage.tsx', import.meta.url), {
    Date, URLSearchParams, Error,
    window: { setTimeout: callback => callback(), clearTimeout() {} },
    fetch: async url => { asked.push(new URL(url, 'http://predbat/').searchParams.get('levels')); return { ok: true, json: async () => ({ status: 'success', total_lines: 1, returned_lines: 0, lines: [] }) } },
    mocks: { react: hooks.react, '/polling': { pollWhileVisible() {} } }
  })
  const buttons = node => Array.isArray(node) ? node.flatMap(buttons) : !node?.props ? [] : [...('aria-pressed' in node.props ? [node.props] : []), ...buttons(node.props.children)]
  let shown
  const render = async () => { hooks.begin(); shown = buttons(LogPage()); hooks.flush(); await settle() }
  const click = async label => { shown.find(button => button.children === label).onClick(); await render() }
  await render()
  for (const label of ['Info', 'Warnings', 'All', 'Errors', 'Errors']) await click(label)
  assert.deepEqual(asked, ['warning,error', 'warning,error,info', 'error,info', '', 'error', ''])
  assert.deepEqual(shown.map(button => button['aria-pressed']), [true, false, false, false])
})
