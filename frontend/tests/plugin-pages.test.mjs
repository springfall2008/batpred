import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)

function load(path, context = {}) {
  const module = { exports: {} }
  const source = fs.readFileSync(new URL(path, import.meta.url), 'utf8')
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, { module, exports: module.exports, URLSearchParams, ...context })
  return module.exports
}

const pluginPages = load('../src/utils/pluginPages.ts')

test('Predbat API URLs preserve ingress roots and normalize leading and trailing slashes', () => {
  for (const [base, route, expected] of [
    ['/', 'route', '/api/route'],
    ['/', '/route', '/api/route'],
    ['/api/hassio_ingress/abc/', '/route', '/api/hassio_ingress/abc/api/route'],
    ['/api/hassio_ingress/abc', '///route', '/api/hassio_ingress/abc/api/route'],
  ]) assert.equal(pluginPages.predbatApiUrl(base, route), expected)
})

test('the modern shell derives the Predbat root with and without ingress', () => {
  assert.equal(pluginPages.predbatWebRoot('/ui/plugin'), '/')
  assert.equal(pluginPages.predbatWebRoot('/api/hassio_ingress/abc/ui/plugin'), '/api/hassio_ingress/abc/')
  assert.equal(pluginPages.predbatWebRoot('/api/hassio_ingress/abc/ui/'), '/api/hassio_ingress/abc/')
})

test('the fragment request uses the canonical API route and preserves query parameters', () => {
  assert.equal(pluginPages.pluginFragmentUrl('?id=example_page&month=3', '/'), '/api/plugin_page?id=example_page&month=3')
  assert.equal(pluginPages.pluginFragmentUrl('', '/api/hassio_ingress/abc/'), '/api/hassio_ingress/abc/api/plugin_page')
})

/** Minimal stand-in for the DOM nodes activatePluginScripts touches. */
function fakeScript(attributes, text) {
  return {
    attributes: Object.entries(attributes).map(([name, value]) => ({ name, value })),
    textContent: text,
    replacedWith: null,
    replaceWith(node) { this.replacedWith = node },
  }
}

test('PluginPage installs the API helper before activating fragment scripts', () => {
  const source = fs.readFileSync(new URL('../src/pages/PluginPage.tsx', import.meta.url), 'utf8')
  assert.ok(source.indexOf('window.predbat =') < source.indexOf('activatePluginScripts(container)'))
  assert.match(source, /predbatApiUrl\(base, route\)/)
})

test('scripts in a plugin fragment are recreated so the browser runs them, in order', () => {
  const inline = fakeScript({ type: 'module', 'data-plugin': 'x' }, 'window.ran = true')
  const external = fakeScript({ src: './api/example.js' }, '')
  const created = []
  const container = {
    querySelectorAll: selector => (selector === 'script' ? [inline, external] : []),
    ownerDocument: {
      createElement(tag) {
        const node = { tag, attributes: {}, textContent: '', async: true, setAttribute(name, value) { this.attributes[name] = value } }
        created.push(node)
        return node
      },
    },
  }

  assert.equal(pluginPages.activatePluginScripts(container), 2)
  assert.equal(inline.replacedWith, created[0])
  assert.equal(external.replacedWith, created[1])
  assert.equal(created[0].tag, 'script')
  assert.deepEqual(created[0].attributes, { type: 'module', 'data-plugin': 'x' })
  assert.equal(created[0].textContent, 'window.ran = true')
  assert.deepEqual(created[1].attributes, { src: './api/example.js' })
  // Dynamically inserted external scripts run asynchronously unless told otherwise.
  assert.equal(created[1].async, false)
})

function renderNavigation(pluginPagesProp, search = '') {
  const navigation = load('../src/components/AppNavigation.tsx', {
    window: { location: { pathname: '/ui/plugin', search }, matchMedia: () => ({ matches: false }) },
    localStorage: { getItem: () => 'light' },
    require(specifier) {
      if (specifier === 'react') return { useState: initial => [typeof initial === 'function' ? initial() : initial, () => {}], useEffect: () => {} }
      if (/\.(css|png)$/.test(specifier)) return {}
      if (specifier === './RestartDialog') return { default: () => null }
      if (specifier === './theme') return { readThemePreference: value => value, resolveTheme: () => 'light', getNextThemePreference: () => 'dark' }
      if (specifier === '../utils/defaultPage') return load('../src/utils/defaultPage.ts')
      if (specifier === '../utils/uiNavigation') return load('../src/utils/uiNavigation.ts')
      return require(specifier)
    },
  })
  const tree = navigation.default({
    currentPage: 'plugin', collapsed: false, layout: 'side', onCollapsedChange() {}, onLayoutChange() {},
    planStatus: 'ready', batterySoc: null, chatEnabled: false, version: '', socBoundaries: { low: 20, medium: 50 },
    pluginPages: pluginPagesProp,
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  return nodes(tree)
}

const text = node => typeof node === 'string' || typeof node === 'number' ? String(node) : !node || typeof node !== 'object' ? '' : [node.props?.children].flat(Infinity).map(text).join('')

test('registered plugin pages appear in a Plugins group, marking the open one as current', () => {
  const nodes = renderNavigation([
    { id: 'example_page', title: 'Example Plugin Page', icon: 'view-dashboard' },
    { id: 'another-page', title: 'Another', icon: null },
  ], '?id=example_page')

  const groups = nodes.filter(node => node.props?.className === 'navigation-group-label').map(text)
  assert.ok(groups.includes('Plugins'), groups.join(', '))
  assert.ok(groups.indexOf('Plugins') < groups.indexOf('Support'), 'Plugins sits before Support')

  const links = nodes.filter(node => node.type === 'a' && node.props.href?.startsWith('./plugin?id='))
  assert.deepEqual(links.map(link => [link.props.href, text(link)]), [
    ['./plugin?id=example_page', 'Example Plugin Page'],
    ['./plugin?id=another-page', 'Another'],
  ])
  // Links stay one level under /ui/, like every other modern page, so relative URLs keep working.
  assert.equal(new URL(links[0].props.href, 'https://example.test/base/ui/dash').pathname, '/base/ui/plugin')
  assert.equal(links[0].props['aria-current'], 'page')
  assert.equal(links[1].props['aria-current'], undefined)
})

test('the Plugins group is left out when no plugin registers a page', () => {
  for (const pages of [[], undefined]) {
    const groups = renderNavigation(pages).filter(node => node.props?.className === 'navigation-group-label').map(text)
    assert.ok(!groups.includes('Plugins'), groups.join(', '))
  }
})

test('the app routes /ui/plugin to the plugin page and feeds the navigation from /api/status', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert.match(app, /const PluginPage = lazy\(\(\) => import\('\.\/pages\/PluginPage'\)\)/)
  assert.match(app, /currentPage === 'plugin' \? <PluginPage pages=\{pluginPages\} \/>/)
  assert.match(app, /const pluginPages = statusData\?\.plugin_pages \?\? \[\]/)
  assert.equal((app.match(/pluginPages=\{pluginPages\}/g) ?? []).length, 1, 'the shared navigation shell receives the plugin pages')
  const backend = fs.readFileSync(new URL('../../apps/predbat/web.py', import.meta.url), 'utf8')
  assert.match(backend, /app\.router\.add_get\("\/ui\/plugin", self\.html_modern_ui\)/)
})

test('a plugin page keeps its own ?page= parameter: the /ui/plugin path decides the current page', () => {
  // App resolves the page once and passes it to the navigation.
  const source = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const expression = source.match(/const currentPage = (.+)/)[1]
  const resolve = (pathname, search) => vm.runInNewContext(expression, {
    resolvePage: load('../src/utils/uiNavigation.ts').resolvePage, window: { location: { pathname, search } }, initialDefaultPage: 'dash',
  })
  assert.equal(resolve('/ui/plugin', '?id=example_page&page=2'), 'plugin')
  // Predbat's own ?page= routing is unchanged elsewhere.
  assert.equal(resolve('/ui/dash', '?page=cards'), 'cards')
  assert.equal(resolve('/ui/', ''), 'dash')
  const nodes = renderNavigation([{ id: 'example_page', title: 'Example', icon: null }], '?id=example_page&page=2')
  const link = nodes.find(node => node.type === 'a' && node.props.href === './plugin?id=example_page')
  assert.equal(link.props['aria-current'], 'page')
})
