import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText

function render({ plan = null, status = null, availability = { plan: true, status: true }, warning = null, complete = true } = {}) {
  let stateIndex = 0
  const values = { 0: plan, 1: status, 6: warning ? { powerFlow: warning } : {}, 7: availability, 8: complete }
  const components = new Map()
  const component = name => {
    if (!components.has(name)) components.set(name, Object.assign(() => null, { displayName: name }))
    return components.get(name)
  }
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module, exports: module.exports, console, URLSearchParams,
    window: { location: { pathname: '/ui/', search: '' } },
    localStorage: { getItem: () => null },
    require(name) {
      if (name === 'react') return {
        useState(initial) { const index = stateIndex++; return [index in values ? values[index] : typeof initial === 'function' ? initial() : initial, () => {}] },
        useRef: initial => ({ current: initial }), useEffect() {}, lazy: () => component('Lazy'), Suspense: component('Suspense')
      }
      if (name === 'react/jsx-runtime') return require(name)
      if (name.endsWith('.css')) return {}
      if (name.includes('useStoredState')) return { useStoredState: () => ['horizontal', () => {}] }
      if (name.includes('useThemeSettings')) return { useThemeSettings: () => ({ draft: { socBoundaries: {} } }) }
      if (name.includes('dataFreshness')) return { snapshotState: () => 'unavailable' }
      return { __esModule: true, default: component(name), PlanDescription: component('PlanDescription') }
    }
  })
  return module.exports.default()
}
function nodes(node) {
  if (!node || typeof node !== 'object') return []
  return [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
}
function text(tree) {
  const children = value => typeof value === 'string' ? value : value?.props ? [value.props.children].flat(Infinity).map(children).join(' ') : ''
  return children(tree)
}
const status = { status: 'Import rates are all zero', mode: 'Monitor', version: 'v10', debug_enable: true }

test('no plan keeps navigation, status and debug tools available', () => {
  const tree = render({ status })
  const all = nodes(tree)
  assert.ok(all.some(node => node.type?.displayName === './components/AppNavigation'))
  assert.ok(all.some(node => node.type?.displayName === './components/StatusCard'))
  assert.ok(all.some(node => node.type?.displayName === './components/DebugPanel' && node.props.planData === null))
  assert.match(text(tree), /No plan available/)
  assert.ok(all.some(node => node.type === 'button' && node.props.children === 'Retry'))
})

test('a connection failure has a distinct message and retains navigation', () => {
  const tree = render({ availability: { plan: false, status: false } })
  assert.match(text(tree), /Unable to load Predbat data/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/AppNavigation'))
})

test('a newly available plan restores the normal dashboard', () => {
  const tree = render({ status, plan: { plan: { timestamp: '2026-12-07T10:00:00Z' } } })
  assert.doesNotMatch(text(tree), /No plan available/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/PlanSummary'))
})


test('recovered status and plan requests show no plan instead of the old connection error', () => {
  const tree = render({ status, availability: { plan: true, status: true } })
  assert.match(text(tree), /No plan available/)
  assert.doesNotMatch(text(tree), /Unable to load Predbat data/)
})

test('planless dashboard displays polling warnings', () => {
  const tree = render({ status, warning: 'Power flow could not be refreshed.' })
  assert.match(text(tree), /Power flow could not be refreshed/)
})

test('polling clears a startup failure after both endpoints recover without a plan', async () => {
  const state = []
  const refs = []
  const effects = []
  const timers = new Map()
  let stateIndex = 0
  let refIndex = 0
  let online = false
  const component = name => Object.assign(() => null, { displayName: name })
  const module = { exports: {} }
  const react = {
    useState(initial) {
      const index = stateIndex++
      if (!(index in state)) state[index] = typeof initial === 'function' ? initial() : initial
      return [state[index], value => { state[index] = typeof value === 'function' ? value(state[index]) : value }]
    },
    useRef(initial) { const index = refIndex++; return refs[index] ??= { current: initial } },
    useEffect(effect) { effects.push(effect) },
    lazy: () => component('Lazy'), Suspense: component('Suspense')
  }
  vm.runInNewContext(compiled, {
    module, exports: module.exports, URLSearchParams, console: { error() {} },
    window: {
      location: { pathname: '/ui/', search: '' },
      setInterval(callback, delay) { timers.set(delay, [...(timers.get(delay) ?? []), callback]); return delay }, clearInterval() {},
      setTimeout() {}, clearTimeout() {}
    },
    localStorage: { getItem: () => null, setItem() {} },
    fetch: async url => {
      if (!online) throw new Error('offline')
      const data = url.endsWith('/plan_data') ? { unchanged: true } : url.endsWith('/status') ? status : {}
      return { ok: true, json: async () => data }
    },
    require(name) {
      if (name === 'react') return react
      if (name === 'react/jsx-runtime') return require(name)
      if (name.endsWith('.css')) return {}
      if (name.includes('useStoredState')) return { useStoredState: () => ['horizontal', () => {}] }
      if (name.includes('useThemeSettings')) return { useThemeSettings: () => ({ draft: { socBoundaries: {} } }) }
      if (name.includes('dataFreshness')) return { snapshotState: () => 'unavailable' }
      if (name.includes('planData')) return { resolvePlanData: (response, cached) => response.unchanged ? cached : response }
      return { __esModule: true, default: component(name), PlanDescription: component('PlanDescription') }
    }
  })
  function update() { stateIndex = 0; refIndex = 0; return module.exports.default() }
  update()
  for (const effect of effects.splice(0)) effect()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(text(update()), /Unable to load Predbat data/)
  online = true
  for (const callback of timers.get(5000)) callback()
  for (const callback of timers.get(30000)) callback()
  await new Promise(resolve => setImmediate(resolve))
  const recovered = text(update())
  assert.match(recovered, /No plan available/)
  assert.doesNotMatch(recovered, /Unable to load Predbat data/)
  online = false
  for (const callback of timers.get(5000)) callback()
  await new Promise(resolve => setImmediate(resolve))
  const oneMissedPoll = text(update())
  assert.match(oneMissedPoll, /No plan available/)
  assert.doesNotMatch(oneMissedPoll, /Unable to load Predbat data/)
  for (const callback of timers.get(5000)) callback()
  await new Promise(resolve => setImmediate(resolve))
  assert.match(text(update()), /Unable to load Predbat data/)
})
