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

test('saved phrases are excluded, and changing them loads the log again and saves them', async () => {
  const hooks = fakeHooks()
  const asked = [], stored = new Map([['predbat-log-exclude', 'charge rate grid\n\n  Skipped ']])
  const { default: LogPage } = loadTs(new URL('../src/pages/LogPage.tsx', import.meta.url), {
    Date, URLSearchParams, Error,
    localStorage: { getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, value) },
    window: { setTimeout: callback => callback(), clearTimeout() {} },
    fetch: async url => { asked.push(new URL(url, 'http://predbat/').searchParams.get('exclude')); return { ok: true, json: async () => ({ status: 'success', total_lines: 1, returned_lines: 0, lines: [] }) } },
    mocks: { react: hooks.react, '/polling': { pollWhileVisible() {} }, '/LogExcludeDialog': { default: 'dialog' } }
  })
  const find = (node, match) => Array.isArray(node) ? node.map(child => find(child, match)).find(Boolean) : !node?.props ? undefined : match(node) ? node : find(node.props.children, match)
  let page
  const render = async () => { hooks.begin(); page = LogPage(); hooks.flush(); await settle() }
  const button = () => find(page, node => node.props['aria-haspopup'] === 'dialog').props
  await render()
  assert.equal(button().children.at(-1), 'Excluding 2')
  button().onClick()
  await render()
  find(page, node => 'onSave' in node.props).props.onSave('')
  await render()
  assert.equal(button().children.at(-1), 'Exclude')
  assert.deepEqual(asked, ['charge rate grid\nSkipped', null])
  assert.equal(stored.get('predbat-log-exclude'), '')
})

test('Clear asks first, then saves no phrases and closes the dialog', () => {
  const hooks = fakeHooks()
  const done = []
  const { default: LogExcludeDialog } = loadTs(new URL('../src/components/LogExcludeDialog.tsx', import.meta.url), {
    mocks: { react: hooks.react, './Modal': { default: 'modal' }, './ConfirmDialog': { __esModule: true, default: 'confirm' } }
  })
  const render = value => { hooks.begin(); return LogExcludeDialog({ value, onSave: saved => done.push(['save', saved]), onClose: () => done.push(['close']) }).props.children }
  const clear = parts => parts.at(-1).props.footer.props.children[0].props
  assert.equal(clear(render('')).disabled, true)
  assert.equal(clear(render('charge rate grid')).disabled, false)
  clear(render('charge rate grid')).onClick()
  assert.deepEqual(done, [])
  render('charge rate grid').find(part => part?.type === 'confirm').props.onConfirm()
  assert.deepEqual(done, [['save', ''], ['close']])
})
