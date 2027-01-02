import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
const statusExpression = app.match(/const navigationPlanStatus = (.+)/)[1]
const freshnessModule = runTs(fs.readFileSync(new URL('../src/utils/dataFreshness.ts', import.meta.url), 'utf8'))
const navigationModule = runTs(fs.readFileSync(new URL('../src/utils/uiNavigation.ts', import.meta.url), 'utf8'), { URLSearchParams })
const source = fs.readFileSync(new URL('../src/components/AppNavigation.tsx', import.meta.url), 'utf8')
const defaultPage = runTs(fs.readFileSync(new URL('../src/utils/defaultPage.ts', import.meta.url), 'utf8'), { URLSearchParams })
const loaded = runTs(source, {
  URLSearchParams,
  window: { location: { pathname: '/ui/config', search: '' }, matchMedia: () => ({ matches: false }) },
  localStorage: { getItem: () => 'light' },
  require(specifier) {
    if (specifier === 'react') return { useState: initial => [typeof initial === 'function' ? initial() : initial, () => {}], useEffect: () => {} }
    if (/\.(css|png)$/.test(specifier)) return {}
    if (specifier === '../utils/defaultPage') return defaultPage
    if (specifier === './RestartDialog') return { default: () => null }
    if (specifier === '../utils/uiNavigation') return navigationModule
    if (specifier === './theme') return { readThemePreference: value => value, resolveTheme: () => 'light', getNextThemePreference: () => 'dark' }
    return require(specifier)
  }
})

function indicator(state) {
  const planTimestamp = state.planData?.plan?.timestamp ? Date.parse(state.planData.plan.timestamp) : null
  const planFreshness = freshnessModule.snapshotState(planTimestamp, Date.parse('2026-10-29T10:01:00Z'), 30 * 60_000, Boolean(state.apiErrors.plan))
  const planStatus = vm.runInNewContext(statusExpression, { ...state, planFreshness })
  const tree = loaded.default({
    collapsed: false, layout: 'horizontal', onCollapsedChange() {}, onLayoutChange() {},
    planStatus, batterySoc: null, chatEnabled: false, version: ''
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  return nodes(tree).find(node => node.props?.className?.startsWith('navigation-plan-status'))
}

const ready = { apiErrors: {}, active: false, statusData: { calculating: false }, planData: { plan: { timestamp: '2026-10-29T10:00:00Z' } } }

for (const [name, overrides] of [
  ['initial data unavailable', { statusData: null, planData: null }],
  ['status unavailable', { statusData: null }],
  ['status missing calculating field', { statusData: {} }],
  ['plan unavailable', { planData: null }],
  ['plan timestamp unavailable', { planData: { plan: {} } }],
  ['status refresh failed', { apiErrors: { status: 'offline' } }],
  ['stale calculating status after failure', { apiErrors: { status: 'offline' }, active: true }]
]) {
  test(`navigation reports unavailable when ${name}`, () => {
    const node = indicator({ ...ready, ...overrides })
    assert.equal(node.props.title, 'Plan status unavailable')
    assert.equal(node.props['aria-label'], 'Plan status unavailable')
    assert.equal(node.props.className, 'navigation-plan-status is-unavailable')
    assert.equal(node.props.children.props.icon.iconName, 'circle-question')
    assert.equal(node.props.children.props.spin, false)
  })
}

test('navigation shows a generated plan only with plan data and an idle status', () => {
  const node = indicator(ready)
  assert.equal(node.props.title, 'Plan generated')
  assert.equal(node.props.children.props.icon.iconName, 'circle-check')
  assert.equal(node.props.className, 'navigation-plan-status is-ready')
})

test('navigation shows calculation in progress, including before the first plan exists', () => {
  const node = indicator({ ...ready, active: true, statusData: { calculating: true }, planData: null })
  assert.equal(node.props.title, 'Predbat is calculating')
  assert.equal(node.props.children.props.icon.iconName, 'circle-notch')
  assert.equal(node.props.children.props.spin, true)
})

test('unrelated power flow failure does not hide a generated plan', () => {
  assert.equal(indicator({ ...ready, apiErrors: { powerFlow: 'offline' } }).props.title, 'Plan generated')
})

test('old plans and failed plan refreshes are explicitly cached', () => {
  for (const state of [
    { ...ready, apiErrors: { plan: 'offline' } },
    { ...ready, planData: { plan: { timestamp: '2026-10-29T08:00:00Z' } } }
  ]) {
    const node = indicator(state)
    assert.equal(node.props.title, 'Showing a cached plan')
    assert.equal(node.props.className, 'navigation-plan-status is-stale')
    assert.equal(node.props.children.props.icon.iconName, 'circle-question')
  }
})

test('default page options come from the internal navigation links', () => {
  const options = loaded.defaultPageOptions
  const values = options.map(option => option.value)
  for (const page of ['dash', 'plan', 'overview', 'charts', 'solar', 'entity', 'cards', 'config', 'theme']) assert.ok(values.includes(page), page)
  assert.equal(options.find(option => option.value === 'theme').label, 'Theme & UI')
  assert.ok(!values.includes('chat'), 'chat may be hidden from the menu, so it is never a start page')
  assert.equal(new Set(values).size, values.length)
})

test('the open phone menu holds focus, and closing it hands the page and focus back', () => {
  const hooks = fakeHooks()
  const focused = []
  const element = name => ({ inert: false, focus() { focused.push(name) } })
  const behind = [element('skip link'), element('header'), element('content')]
  const listeners = new Map()
  const wide = { matches: false, addEventListener: (type, listener) => listeners.set(type, listener), removeEventListener: type => listeners.delete(type) }
  const document = {
    documentElement: { style: { overflow: '' } },
    // No top-bar dropdown is open
    querySelector: selector => selector.includes('[open]') ? null : element(selector),
    querySelectorAll: () => behind
  }
  const window = {
    matchMedia: () => wide,
    // Only a capture listener on the window comes before the page's own Escape handlers
    addEventListener: (type, listener, capture) => { if (capture && type === 'keydown') listeners.set(type, listener) },
    removeEventListener: (type, _listener, capture) => { if (capture) listeners.delete(type) }
  }
  let stopped = 0
  const press = key => listeners.get('keydown')({ key, stopPropagation() { stopped += 1 } })
  const { default: Navigation } = loadTs(new URL('../src/components/AppNavigation.tsx', import.meta.url), {
    URLSearchParams, document, window,
    // flushSync renders before it returns
    mocks: { react: hooks.react, 'react-dom': { flushSync: update => { update(); render() } }, '.png': {}, RestartDialog: { default: () => null } }
  })
  const render = () => {
    hooks.begin()
    const tree = Navigation({ currentPage: 'dash', collapsed: false, layout: 'horizontal', onCollapsedChange() {}, planStatus: 'ready', batterySoc: null, chatEnabled: false, version: '' })
    hooks.flush()
    return tree
  }
  const click = name => nodes(render()).find(node => node.props?.className === name).props.onClick()
  const inert = () => behind.map(item => item.inert)

  render()
  // The top bar's own Escape listener is always there; only the drawer's come and go
  listeners.clear()

  for (const close of [
    () => press('Escape'),
    () => listeners.get('change')(),
    () => click('navigation-mobile-close'),
    () => click('navigation-backdrop')
  ]) {
    focused.length = 0
    click('mobile-menu-button')
    render()
    assert.deepEqual(inert(), [true, true, true])
    assert.equal(document.documentElement.style.overflow, 'hidden')
    press('a')
    render()
    assert.deepEqual(focused, ['.navigation-mobile-close'])
    close()
    render()
    assert.deepEqual(inert(), [false, false, false])
    assert.equal(document.documentElement.style.overflow, '')
    assert.deepEqual(focused, ['.navigation-mobile-close', '.mobile-menu-button'])
    assert.equal(listeners.size, 0)
  }
  // Escape belongs to the menu alone: the page behind may have a batch selection or a half-typed value to lose
  assert.equal(stopped, 1)

  // Restarting closes the menu before its dialog opens, so the dialog can hand focus back
  focused.length = 0
  click('mobile-menu-button')
  const restart = nodes(render()).find(node => node.props?.className === 'navigation-item navigation-item-button')
  restart.props.onClick({ currentTarget: { closest: () => assert.fail('the phone menu has no dropdown to close') } })
  assert.deepEqual(inert(), [false, false, false])
  assert.deepEqual(focused, ['.navigation-mobile-close', '.mobile-menu-button'])

  // In the top bar the dropdown closes instead, after its heading has taken the focus
  const steps = []
  nodes(render()).find(node => node.props?.className === 'navigation-item navigation-item-button').props.onClick({
    currentTarget: { closest: () => ({ querySelector: selector => ({ focus: () => steps.push(selector) }), removeAttribute: name => steps.push(name) }) }
  })
  assert.deepEqual(steps, ['summary', 'open'])

  // The navigation handler runs straight after the link's own, and moves focus into the page
  click('mobile-menu-button')
  const link = nodes(render()).find(node => node.type === 'a' && node.props.href === './plan' && node.props.onClick)
  assert.deepEqual(inert(), [true, true, true])
  link.props.onClick()
  assert.deepEqual(inert(), [false, false, false])
})

test('an open top-bar menu closes on Escape, on a press elsewhere and when the window loses focus', () => {
  const hooks = fakeHooks()
  const listeners = {}
  const focused = []
  class Node {}
  const inside = new Node()
  const menu = { open: true, contains: target => target === inside, querySelector: selector => ({ focus: () => focused.push(selector) }) }
  const document = { activeElement: inside, querySelector: selector => selector.includes('.navigation-group[open]') && menu.open ? menu : null }
  const { default: Navigation } = loadTs(new URL('../src/components/AppNavigation.tsx', import.meta.url), {
    URLSearchParams, Node, document,
    window: { addEventListener: (type, listener) => { listeners[type] = listener }, removeEventListener: type => { delete listeners[type] } },
    mocks: { react: hooks.react, 'react-dom': {}, '.png': {}, RestartDialog: { default: () => null } }
  })
  hooks.begin()
  Navigation({ currentPage: 'dash', collapsed: false, layout: 'horizontal', onCollapsedChange() {}, planStatus: 'ready', batterySoc: null, chatEnabled: false, version: '' })
  hooks.flush()

  let stopped = 0
  const press = key => listeners.keydown({ key, stopPropagation() { stopped += 1 } })
  press('a')
  listeners.pointerdown({ target: inside })
  assert.equal(menu.open, true)

  press('Escape')
  assert.equal(menu.open, false)
  assert.deepEqual(focused, ['summary'])
  press('Escape')
  assert.equal(stopped, 1, 'with no menu open, Escape is left to the page')

  for (const [type, target] of [['pointerdown', new Node()], ['blur', {}]]) {
    menu.open = true
    listeners[type]({ target })
    assert.equal(menu.open, false, type)
  }
  assert.deepEqual(focused, ['summary'], 'a press elsewhere keeps the focus it moved')

  hooks.unmount()
  assert.deepEqual(listeners, {})
})

test('apps.yaml errors put a warning linked to Apps in the menu and on the phone top bar', () => {
  const render = configErrors => {
    const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
    return nodes(loaded.default({ collapsed: false, layout: 'side', planStatus: 'ready', batterySoc: 50, socBoundaries: { low: 10, medium: 30 }, chatEnabled: false, version: '', configErrors }))
  }
  const warnings = tree => tree.filter(node => node.props?.className === 'navigation-config-warning')
  assert.equal(warnings(render(0)).length, 0)
  assert.equal(warnings(render(undefined)).length, 0)
  const tree = render(2)
  assert.equal(warnings(tree).length, 2)
  for (const className of ['mobile-app-header', 'navigation-live-status']) {
    const [parent] = tree.filter(node => node.props?.className === className)
    const [warning] = warnings([parent.props.children].flat())
    assert.equal(warning.props.href, './apps')
    assert.equal(warning.props['aria-label'], 'apps.yaml has 2 errors')
  }
  assert.equal(warnings(render(1))[0].props['aria-label'], 'apps.yaml has 1 error')
})
