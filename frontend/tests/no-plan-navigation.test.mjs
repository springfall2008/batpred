import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 } }).outputText

function render({ plan = null, status = null, error = null, complete = true } = {}) {
  let stateIndex = 0
  const values = { 0: plan, 1: status, 7: error, 8: complete }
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
  const tree = render({ error: 'Predbat dashboard data could not be loaded.' })
  assert.match(text(tree), /Unable to load Predbat data/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/AppNavigation'))
})

test('a newly available plan restores the normal dashboard', () => {
  const tree = render({ status, plan: { plan: { timestamp: '2026-12-07T10:00:00Z' } } })
  assert.doesNotMatch(text(tree), /No plan available/)
  assert.ok(nodes(tree).some(node => node.type?.displayName === './components/PlanSummary'))
})
