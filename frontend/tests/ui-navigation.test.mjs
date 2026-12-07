import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/uiNavigation.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText

function navigate(current, href, options = {}) {
  let prevented = false, pushed, dispatched, scrolled = false, focused = false
  const link = { href, target: options.linkTarget ?? '', hasAttribute: name => name === 'download' && !!options.download }
  const event = { button: 0, target: { closest: () => link }, preventDefault: () => { prevented = true }, ...options }
  const window = { location: { href: current }, history: { pushState: (_state, _title, url) => { pushed = url } }, dispatchEvent: event => { dispatched = event.type }, scrollTo: (x, y) => { scrolled = x === 0 && y === 0 } }
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, URL, URLSearchParams, window, document: { getElementById: id => id === 'main-content' ? { focus: options => { focused = options.preventScroll === true } } : null }, PopStateEvent: class { constructor(type) { this.type = type } } })
  module.exports.navigatePlanPage(event)
  return { prevented, pushed, dispatched, scrolled, focused }
}

test('plan navigation stays within the ingress base and updates browser history', () => {
  const base = 'https://example.test/api/hassio_ingress/token/ui/'
  assert.deepEqual(navigate(base + 'dash', base + 'plan'), { prevented: true, pushed: base + 'plan', dispatched: 'popstate', scrolled: true, focused: true })
  assert.deepEqual(navigate(base + 'plan', base + 'charts'), { prevented: true, pushed: base + 'charts', dispatched: 'popstate', scrolled: true, focused: true })
  assert.deepEqual(navigate(base + 'plan', base + 'plan'), { prevented: true, pushed: undefined, dispatched: undefined, scrolled: false, focused: false })
})

test('editors, external links and modified clicks retain normal browser navigation', () => {
  const base = 'https://example.test/instance/ui/'
  for (const [current, target, options] of [
    ['theme', 'plan', {}], ['plan', 'theme', {}], ['overview', 'plan', {}],
    ['plan', 'plan', { ctrlKey: true }], ['plan', 'charts', { linkTarget: '_blank' }],
    ['plan', 'charts', { download: true }], ['plan', 'charts#section', {}],
    ['plan', 'https://other.test/ui/charts', {}], ['plan', '../other/ui/charts', {}],
    ['plan', 'dash?page=entity', {}]
  ]) {
    const href = target.startsWith('https:') ? target : new URL(target, base).href
    assert.equal(navigate(base + current, href, options).prevented, false, `${current} to ${target}`)
  }
})


test('page resolution handles ingress, trailing slashes, queries and plugin pages', () => {
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, URLSearchParams })
  const resolve = module.exports.resolvePage
  for (const [path, search, expected] of [
    ['/ui/', '', 'dash'], ['/ingress/token/ui/plan/', '', 'plan'],
    ['/ui/', '?page=charts', 'charts'], ['/ui/plugin', '?id=x&page=2', 'plugin'],
    ['/ui/plugin/', '?page=2', 'plugin']
  ]) assert.equal(resolve(path, search), expected)
})

test('app and navigation connect fast navigation and lazy chart loading', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const menu = fs.readFileSync(new URL('../src/components/AppNavigation.tsx', import.meta.url), 'utf8')
  assert.match(app, /addEventListener\('popstate', update\)/)
  assert.equal((app.match(/<main[^>]*onClick=\{navigatePlanPage\}/g) ?? []).length, 2)
  assert.match(menu, /<nav[^>]*onClick=\{navigatePlanPage\}/)
  assert.match(app, /ChartsPage = lazy\(\(\) => import\('\.\/pages\/ChartsPage'\)\)/)
  for (const source of [app, menu]) assert.match(source, /resolvePage\(window\.location\.pathname, window\.location\.search\)/)
})
