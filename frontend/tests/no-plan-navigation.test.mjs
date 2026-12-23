import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText

// Runs App with real hook state, fake timers and a fake fetch, so tests don't depend on hook order.
function mount(respond) {
  const state = []
  const refs = []
  const effects = []
  const timers = new Map()
  let stateIndex = 0
  let refIndex = 0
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
    lazy: () => component('Lazy'), Suspense: component('Suspense'), Component: class {}
  }
  vm.runInNewContext(compiled, {
    module, exports: module.exports, URLSearchParams, console: { error() {} },
    window: {
      location: { pathname: '/ui/', search: '' },
      setInterval(callback, delay) { timers.set(delay, [...(timers.get(delay) ?? []), callback]); return delay }, clearInterval() {},
      setTimeout() {}, clearTimeout() {}, addEventListener() {}, removeEventListener() {}
    },
    localStorage: { getItem: () => null, setItem() {} },
    document: { hidden: false, documentElement: { dataset: {} }, addEventListener() {}, removeEventListener() {} },
    fetch: async url => ({ ok: true, json: async () => respond(url.slice(url.lastIndexOf('/') + 1)) }),
    require(name) {
      if (name === 'react') return react
      if (name === 'react/jsx-runtime') return require(name)
      if (name.endsWith('.css')) return {}
      if (name.includes('useStoredState')) return { useStoredState: () => ['horizontal', () => {}] }
      if (name.includes('useThemePreference')) return { useThemePreference: () => ['auto', () => {}, 'light'] }
      if (name.includes('useThemeSettings')) return { useThemeSettings: () => ({ draft: { socBoundaries: {} } }) }
      if (name.includes('dataFreshness')) return { snapshotState: () => 'unavailable' }
      if (name.includes('uiNavigation')) return { navigatePlanPage() {}, reloadOnChunkError: load => load, resolvePage: () => 'dash' }
      if (name.includes('defaultPage')) return { LAST_PAGE: 'last', defaultPageStorageKey: () => 'default', lastPageStorageKey: () => 'last', readPageSetting: (_key, _allowed, fallback) => fallback, resolveStartPage: page => page, shouldRememberPage: () => false, writePageSetting() {} }
      if (name.endsWith('/AppNavigation')) return { __esModule: true, default: component(name), defaultPageOptions: [] }
      if (name.includes('planData')) return { planDataQuery: () => '', resolvePlanData: (response, cached) => response.unchanged ? cached : response.plan ? response : null }
      return { __esModule: true, default: component(name), PlanDescription: component('PlanDescription') }
    }
  })
  const settle = () => new Promise(resolve => setImmediate(resolve))
  const app = {
    render() { stateIndex = 0; refIndex = 0; return module.exports.default() },
    async tick(delay) { for (const callback of timers.get(delay)) callback(); await settle() },
    async start() { app.render(); for (const effect of effects.splice(0)) effect(); await settle(); return app.render() }
  }
  return app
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
const offline = () => { throw new Error('offline') }
const noPlan = name => name === 'plan_data' ? { unchanged: true } : name === 'status' ? status : {}

test('no plan keeps navigation, status and debug tools available', async () => {
  const tree = await mount(noPlan).start()
  const all = nodes(tree)
  assert.ok(all.some(node => node.type?.displayName === './components/AppNavigation'))
  assert.ok(all.some(node => node.type?.displayName === './components/StatusCard'))
  assert.ok(all.some(node => node.type?.displayName === './components/DebugPanel' && node.props.planData === null))
  assert.ok(all.some(node => node.type === 'h1' && node.props.children === 'No plan available'))
  assert.ok(all.some(node => node.type === 'button' && node.props.children === 'Retry'))
})

test('a connection failure has a distinct message and retains navigation', async () => {
  const tree = await mount(offline).start()
  assert.match(text(tree), /Unable to load Predbat data/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/AppNavigation'))
})

test('a newly available plan restores the normal dashboard', async () => {
  const tree = await mount(name => name === 'plan_data' ? { plan: { timestamp: '2026-12-07T10:00:00Z' } } : noPlan(name)).start()
  assert.doesNotMatch(text(tree), /No plan available/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/PlanSummary'))
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/StatusCard'))
})

test('planless dashboard displays polling warnings', async () => {
  const app = mount(name => name === 'power_flow' ? offline() : noPlan(name))
  await app.start()
  await app.tick(5000)
  assert.match(text(app.render()), /Power flow could not be refreshed/)
})

test('retry is disabled and says so while its requests run', async () => {
  let pending = false
  const app = mount(name => pending ? new Promise(() => {}) : noPlan(name))
  const button = tree => nodes(tree).find(node => node.type === 'button')
  const retry = button(await app.start())
  pending = true
  retry.props.onClick()
  const busy = button(app.render())
  assert.equal(busy.props.disabled, true)
  assert.equal(busy.props.children, 'Retrying…')
})

test('polling clears a startup failure after both endpoints recover without a plan', async () => {
  let online = false
  const app = mount(name => online ? noPlan(name) : offline())
  assert.match(text(await app.start()), /Unable to load Predbat data/)
  online = true
  await app.tick(5000)
  await app.tick(30000)
  const recovered = text(app.render())
  assert.match(recovered, /No plan available/)
  assert.doesNotMatch(recovered, /Unable to load Predbat data/)
  online = false
  await app.tick(5000)
  const oneMissedPoll = text(app.render())
  assert.match(oneMissedPoll, /No plan available/)
  assert.doesNotMatch(oneMissedPoll, /Unable to load Predbat data/)
  await app.tick(5000)
  assert.match(text(app.render()), /Unable to load Predbat data/)
})
