import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/PlanPage.tsx', import.meta.url), 'utf8')

function render(states, fetch, props = {}, globals = {}) {
  let index = 0
  const updates = []
  let effect
  let deps
  const react = { useState(initial) { const slot = index++; return [states[slot] ?? initial, (value) => { updates[slot] = value }] }, useEffect(callback, effectDeps) { effect = callback; deps = effectDeps } }
  const tree = runTs(source, { ...globals, fetch, AbortController, encodeURIComponent, require(name) {
    if (name === 'react') return react
    if (name === 'react/jsx-runtime') return require(name)
    if (name.endsWith('.css')) return {}
    if (name.endsWith('/useDebugSnapshots')) return { useDebugSnapshots: () => [] }
    if (name.endsWith('/usePlanOptionsChange')) return { usePlanOptionsChange() {} }
    if (name === '../utils/plan') return { selectPlanView: (view, plan, yesterday, baseline) => view === 'plan' ? plan : view === 'yesterday' ? yesterday : baseline, shouldShowPlanDebug: () => false, storedPlanOption: () => 'on' }
    return { __esModule: true, default: Object.assign(() => null, { module: name }) }
  } }).default({ plan: { rows: [] }, yesterday: { rows: [] }, historyDays: ['2026-12-03', '2026-12-05'], historyDayEvents: { '2026-12-05': ['Free electricity'] }, baseline: null, overrides: {}, socBoundaries: {}, onOverrideSubmitted() {}, ...props })
  return { tree, effect, deps, updates }
}

function find(node, predicate) {
  if (!node || typeof node !== 'object') return null
  if (predicate(node)) return node
  const children = node.props?.children
  for (const child of Array.isArray(children) ? children.flat(Infinity) : [children]) {
    const result = find(child, predicate)
    if (result) return result
  }
  return null
}

const settle = () => new Promise((resolve) => setImmediate(resolve))

test('the Detailed Plan button scrolls to the table heading and focuses it, and needs a plan', () => {
  const calls = []
  const heading = { scrollIntoView: () => calls.push('scroll'), focus: (options) => calls.push(options.preventScroll ? 'focus' : 'focus and scroll') }
  const document = { querySelector: (selector) => selector === '.plan-table-header h2' ? heading : null }
  const jump = (view) => find(render([view], null, {}, { document }).tree, (node) => node.type === 'button' && node.props.children === 'Detailed Plan')

  jump('plan').props.onClick()
  assert.deepEqual(calls, ['scroll', 'focus'])
  assert.equal(jump('baseline'), null)
  // The heading it looks for, which only takes focus with a tabIndex
  assert.match(fs.readFileSync(new URL('../src/components/PlanTable.tsx', import.meta.url), 'utf8'), /className="plan-table-header">\s*<div>\s*<h2 tabIndex=\{-1\}>/)
})

test('Show debug reaches the plan straight away, and is offered only on the live plan (#7085)', () => {
  const stored = {}
  const hooks = fakeHooks()
  const window = new EventTarget()
  const load = path => loadTs(new URL(path, import.meta.url), {
    mocks: { react: hooks.react, '/PlanTable': { __esModule: true, default: function PlanTable() {} }, '/PlanVisual': {}, '/PlanSummary': {}, '/PlanBillingSummary': {}, '/useDebugSnapshots': { useDebugSnapshots: () => [] } },
    localStorage: { getItem: key => stored[key] ?? null }, window, Event
  })
  const { default: PlanPage } = load('../src/pages/PlanPage.tsx')
  const plan = { rows: [], plan_debug: false }
  let tree
  const table = () => {
    hooks.begin()
    tree = nodes(PlanPage({ plan, yesterday: plan, historyDays: [], historyDayEvents: {}, overrides: {} }))
    hooks.flush()
    return tree.find(node => node.type?.name === 'PlanTable').props
  }
  assert.equal(table().debugEnabled, false)
  assert.equal(table().offerDebug, true)
  assert.equal(table().offerSections, true, 'the cog offers Visible sections on the Plan page')
  stored['predbat-plan-debug'] = 'on'
  assert.equal(table().debugEnabled, true)
  tree.find(node => node.props?.children === 'History').props.onClick()
  assert.equal(table().debugEnabled, false)
  assert.equal(table().offerDebug, false)
})

test('the Plan Summary and Plan Timeline can each be hidden from the Plan page, and the link past them goes with both', () => {
  const stored = {}
  const hooks = fakeHooks()
  const { default: PlanPage } = loadTs(new URL('../src/pages/PlanPage.tsx', import.meta.url), {
    mocks: { react: hooks.react, ...Object.fromEntries(['PlanTable', 'PlanVisual', 'PlanSummary', 'PlanBillingSummary'].map(name => [`/${name}`, { __esModule: true, default: { name } }])), '/useDebugSnapshots': { useDebugSnapshots: () => [] } },
    localStorage: { getItem: key => stored[key] ?? null }, window: new EventTarget()
  })
  const plan = { rows: [], plan_debug: false }
  const sections = () => {
    hooks.begin()
    const tree = nodes(PlanPage({ plan, yesterday: plan, historyDays: [], historyDayEvents: {}, overrides: {} }))
    hooks.flush()
    return tree.map(node => node.props?.children === 'Detailed Plan' ? 'link' : node.type?.name).filter(name => ['link', 'PlanSummary', 'PlanVisual', 'PlanTable'].includes(name))
  }
  assert.deepEqual(sections(), ['link', 'PlanSummary', 'PlanVisual', 'PlanTable'])
  stored['predbat-plan-summary'] = 'off'
  assert.deepEqual(sections(), ['link', 'PlanVisual', 'PlanTable'])
  stored['predbat-plan-timeline'] = 'off'
  assert.deepEqual(sections(), ['PlanTable'])
})

test('a saved plan option redraws everything that uses it, until it leaves the page', () => {
  const window = new EventTarget()
  const hooks = fakeHooks()
  let redraws = 0
  const useState = initial => [hooks.react.useState(initial)[0], () => { redraws++ }]
  const { planOptionsChanged, usePlanOptionsChange } = loadTs(new URL('../src/hooks/usePlanOptionsChange.ts', import.meta.url), { mocks: { react: { ...hooks.react, useState } }, window, Event })
  hooks.begin()
  usePlanOptionsChange()
  usePlanOptionsChange()
  hooks.flush()
  planOptionsChanged()
  assert.equal(redraws, 2)
  hooks.unmount()
  planOptionsChanged()
  assert.equal(redraws, 2)
  // Both read the options from storage, so each has to listen
  for (const path of ['pages/PlanPage', 'components/PlanTable']) assert.match(fs.readFileSync(new URL(`../src/${path}.tsx`, import.meta.url), 'utf8'), /^  usePlanOptionsChange\(\)$/m)
})

test('history picker shows dated buttons and events, with yesterday selected', () => {
  const { tree } = render(['yesterday'], () => { throw new Error('unexpected fetch') })
  const picker = find(tree, (node) => node.props?.['aria-label'] === 'History day')
  const buttons = picker.props.children.flat()
  assert.equal(buttons.length, 3)
  assert.equal(buttons[0].props.children[0], new Date('2026-12-03T12:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' }))
  const dot = buttons[1].props.children[1]
  assert.match(dot.props.title, /Free electricity/)
  assert.equal(dot.props.children[0].props['aria-hidden'], 'true')
  assert.equal(dot.props.children[1].props.className, 'visually-hidden')
  assert.match(dot.props.children[1].props.children, /events: Free electricity/)
  assert.equal(buttons[0].props.children[1], null)
  assert.equal(buttons[2].props.children[0], 'Yesterday + today')
  assert.equal(buttons[2].props['aria-pressed'], true)
})

test('yesterday events mark the default history button', () => {
  const { tree } = render(['yesterday'], () => { throw new Error('unexpected fetch') }, { yesterday: { rows: [], history_events: ['Saving session'] } })
  const picker = find(tree, (node) => node.props?.['aria-label'] === 'History day')
  const button = picker.props.children.flat().at(-1)
  assert.match(button.props.children[1].props.title, /Saving session/)
  assert.match(button.props.children[1].props.children[1].props.children, /events: Saving session/)
})

test('a removed history day falls back to yesterday and clears its stale plan', () => {
  const stalePlan = { rows: [], id: 'stale' }
  const page = render(['yesterday', '2026-12-03', { day: '2026-12-03', plan: stalePlan }, 'error'], () => { throw new Error('unexpected fetch') }, { historyDays: ['2026-12-05'] })
  const picker = find(page.tree, (node) => node.props?.['aria-label'] === 'History day')
  assert.equal(picker.props.children.flat().at(-1).props['aria-pressed'], true)
  assert.equal(find(page.tree, (node) => node.props?.plan?.id === 'stale'), null)
  page.effect()
  assert.equal(page.updates[1], 'yesterday')
  assert.equal(page.updates[2], null)
  assert.equal(page.updates[3], null)
})

test('selecting a history day loads its plan and handles failures', async () => {
  const plan = { rows: [], id: 'older' }
  let requested
  const page = render(['yesterday', '2026-12-05'], async (url) => { requested = url; return { ok: true, json: async () => plan } })
  page.effect()
  await settle()
  assert.equal(requested, '../api/plan_history?date=2026-12-05')
  assert.equal(page.updates[2].day, '2026-12-05')
  assert.equal(page.updates[2].plan, plan)
  assert.equal(page.updates[3], null)
  const failed = render(['yesterday', '2026-12-03'], async () => ({ ok: false }))
  failed.effect()
  await settle()
  assert.equal(failed.updates[3], 'error')
})

test('aborted history requests cannot replace a newer selection', async () => {
  let resolve
  const page = render(['yesterday', '2026-12-03'], () => new Promise((done) => { resolve = done }))
  const cancel = page.effect()
  cancel()
  resolve({ ok: true, json: async () => ({ rows: [] }) })
  await settle()
  assert.equal(page.updates[2], undefined)
  assert.equal(page.updates[3], undefined)
})

test('a loaded day stays on screen while it reloads or if the reload fails', () => {
  const loaded = { rows: [], id: 'loaded' }
  for (const status of ['loading', 'error']) {
    const page = render(['yesterday', '2026-12-05', { day: '2026-12-05', plan: loaded }, status], () => { throw new Error('unexpected fetch') })
    assert.ok(find(page.tree, (node) => node.props?.plan?.id === 'loaded'))
    assert.equal(find(page.tree, (node) => node.props?.role === 'status'), null)
  }
  const other = render(['yesterday', '2026-12-03', { day: '2026-12-05', plan: loaded }, 'loading'], () => { throw new Error('unexpected fetch') })
  assert.ok(find(other.tree, (node) => node.props?.role === 'status'))
})

test('the history day reloads when Predbat rebuilds the days, not on every plan refresh', () => {
  const states = ['yesterday', '2026-12-05']
  const first = render(states, () => {}, { historyDays: ['2026-12-03', '2026-12-05'] })
  const refreshed = render(states, () => {}, { historyDays: ['2026-12-03', '2026-12-05'] })
  const rebuilt = render(states, () => {}, { historyDays: ['2026-12-04', '2026-12-05'] })
  assert.ok(first.deps.every((dep) => dep === null || typeof dep !== 'object'))
  assert.deepEqual([...refreshed.deps], [...first.deps])
  assert.notDeepEqual([...rebuilt.deps], [...first.deps])
})

test('the shown history day reloads on each new plan, so a billing revision of that day is picked up', () => {
  const states = ['yesterday', '2026-12-05']
  const first = render(states, () => {}, { plan: { rows: [], timestamp: '2026-12-12T10:00:00+00:00' } })
  const same = render(states, () => {}, { plan: { rows: [], timestamp: '2026-12-12T10:00:00+00:00' } })
  const next = render(states, () => {}, { plan: { rows: [], timestamp: '2026-12-12T10:05:00+00:00' } })
  assert.deepEqual([...same.deps], [...first.deps])
  assert.notDeepEqual([...next.deps], [...first.deps])
})

test('the billing summary shows above the table on History only', () => {
  const yesterday = { rows: [{}], billing_summary: {} }
  const summaryFor = (view) => find(render([view], () => {}, { plan: { rows: [{}] }, yesterday }).tree, (node) => node.type?.module === '../components/PlanBillingSummary')
  assert.equal(summaryFor('yesterday').props.plan, yesterday)
  assert.equal(summaryFor('plan'), null)
})
