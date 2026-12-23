import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/uiNavigation.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText

function navigate(current, href, options = {}, shownPage) {
  let prevented = false, pushed, dispatched, scrolled = false, focused = false, closed = false
  const dropdown = options.dropdown && { removeAttribute: name => { closed = name === 'open' } }
  const link = { href, target: options.linkTarget ?? '', hasAttribute: name => name === 'download' && !!options.download, closest: selector => selector === 'details[name]' ? dropdown : null }
  const event = { button: 0, target: { closest: () => link }, preventDefault: () => { prevented = true }, ...options }
  const window = { location: { href: current }, history: { pushState: (_state, _title, url) => { pushed = url } }, dispatchEvent: event => { dispatched = event.type }, scrollTo: (x, y) => { scrolled = x === 0 && y === 0 } }
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, URL, URLSearchParams, window, document: { getElementById: id => id === 'main-content' ? { focus: options => { focused = options.preventScroll === true } } : null }, PopStateEvent: class { constructor(type) { this.type = type } } })
  module.exports.navigatePlanPage(event, shownPage)
  return options.dropdown ? { prevented, pushed, closed } : { prevented, pushed, dispatched, scrolled, focused }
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
  // The default page only applies to a bare URL; explicit links and plugin pages win.
  for (const [path, search, expected] of [
    ['/ui/', '', 'plan'], ['/ui', '', 'plan'], ['/api/hassio_ingress/token/ui/', '', 'plan'],
    ['/ui/charts', '', 'charts'], ['/api/hassio_ingress/token/ui/', '?page=entity', 'entity'],
    ['/ui/plugin', '?page=cards&id=example', 'plugin']
  ]) assert.equal(resolve(path, search, 'plan'), expected)
})

test('app and navigation connect fast navigation and lazy chart loading', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const menu = fs.readFileSync(new URL('../src/components/AppNavigation.tsx', import.meta.url), 'utf8')
  assert.match(app, /addEventListener\('popstate', update\)/)
  assert.match(app, /const navigate = \(event: MouseEvent<HTMLElement>\) => navigatePlanPage\(event, currentPage\)/)
  assert.equal((app.match(/<main[^>]*onClick=\{navigate\}/g) ?? []).length, 2)
  assert.match(menu, /<nav[^>]*onClick=\{event => navigatePlanPage\(event, currentPage\)\}/)
  assert.match(app, /ChartsPage = lazy\(reloadOnChunkError\(\(\) => import\('\.\/pages\/ChartsPage'\)\)\)/)
  // A chunk that still fails after the reload must not unmount the whole app.
  assert.match(app, /<PageLoadBoundary>\s*<Suspense fallback=\{[^}]*\}>\s*<ChartsPage /)
  assert.match(app, /static getDerivedStateFromError\(\)/)
  assert.match(app, /resolvePage\(window\.location\.pathname, window\.location\.search, initialDefaultPage\)/)
})

test('a bare URL showing a default editor page keeps normal navigation', () => {
  const base = 'https://example.test/ui/'
  assert.equal(navigate(base, base + 'plan', {}, 'config').prevented, false)
  assert.equal(navigate(base, base + 'plan', {}, 'charts').prevented, true)
  assert.equal(navigate(base, base + 'plan').prevented, true)
})

test('fast navigation closes the top-layout dropdown it was chosen from', () => {
  const base = 'https://example.test/ui/'
  assert.deepEqual(navigate(base + 'plan', base + 'charts', { dropdown: true }), { prevented: true, pushed: base + 'charts', closed: true })
  assert.deepEqual(navigate(base + 'plan', base + 'theme', { dropdown: true }), { prevented: false, pushed: undefined, closed: false })
})

// stored = null models a browser that blocks storage: the sessionStorage getter throws.
async function loadChunk(load, stored = {}) {
  let reloaded = false
  const storage = { getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value }, removeItem: key => { delete stored[key] } }
  const window = { location: { reload: () => { reloaded = true } } }
  Object.defineProperty(window, 'sessionStorage', { get() { if (stored === null) throw new Error('SecurityError'); return storage } })
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, window })
  const outcome = await Promise.race([module.exports.reloadOnChunkError(load)().then(value => ({ value }), error => ({ error: error.message })), new Promise(resolve => setTimeout(() => resolve({ pending: true }), 20))])
  return { ...outcome, reloaded, stored }
}

test('a failed lazy page reloads once, then reports the error', async () => {
  const failing = () => Promise.reject(new Error('chunk'))
  assert.deepEqual(await loadChunk(failing), { pending: true, reloaded: true, stored: { 'predbat-chunk-reload': '1' } })
  assert.deepEqual(await loadChunk(failing, { 'predbat-chunk-reload': '1' }), { error: 'chunk', reloaded: false, stored: { 'predbat-chunk-reload': '1' } })
  assert.deepEqual(await loadChunk(() => Promise.resolve('page'), { 'predbat-chunk-reload': '1' }), { value: 'page', reloaded: false, stored: {} })
})

test('a lazy page still loads, and a failure is reported without a reload, when storage is blocked', async () => {
  assert.deepEqual(await loadChunk(() => Promise.resolve('page'), null), { value: 'page', reloaded: false, stored: null })
  assert.deepEqual(await loadChunk(() => Promise.reject(new Error('chunk')), null), { error: 'chunk', reloaded: false, stored: null })
})
