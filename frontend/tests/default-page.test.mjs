import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/defaultPage.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
const module = { exports: {} }
const storage = new Map()
const localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) }
vm.runInNewContext(code, { module, exports: module.exports, URLSearchParams, localStorage })
const { defaultPageStorageKey, lastPageStorageKey, offeredStartPages, pageFromLink, readPageSetting, resolveStartPage, shouldRememberPage, writePageSetting } = module.exports
const pages = ['dash', 'plan', 'overview', 'charts', 'entity', 'cards']
const navigation = { exports: {} }
vm.runInNewContext(ts.transpileModule(fs.readFileSync(new URL('../src/utils/uiNavigation.ts', import.meta.url), 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { module: navigation, exports: navigation.exports, URLSearchParams })
const { resolvePage } = navigation.exports

test('navigation links supply internal page identifiers', () => {
  assert.equal(pageFromLink('./plan'), 'plan')
  assert.equal(pageFromLink('./dash?page=entity'), 'entity')
  assert.equal(pageFromLink('../?ui=classic'), null)
  assert.equal(pageFromLink('https://example.com'), null)
})

test('changing the preference keeps the current page until the next load', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const lines = app.match(/  const \[initialDefaultPage\] = .*\n  const currentPage = .*\n/)
  assert.ok(lines, 'App should capture the initial preference before resolving the page')
  const render = new Function('useState', 'defaultPage', 'window', 'resolvePage', 'defaultPages', 'resolveStartPage', 'readPageSetting', 'lastPageStorageKey', 'pathname', `${lines[0]}return currentPage`)
  const allowed = [...pages, 'theme']
  const location = { pathname: '/ui/', search: '' }
  let initialValue
  const useState = initialise => [initialValue ??= initialise()]

  assert.equal(render(useState, 'theme', { location }, resolvePage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'theme')
  assert.equal(render(useState, 'plan', { location }, resolvePage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'theme')
  assert.equal(render(initialise => [initialise()], 'plan', { location }, resolvePage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'plan')
  location.pathname = '/ui/charts'
  assert.equal(render(useState, 'plan', { location }, resolvePage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'charts')
  location.pathname = '/ui/plugin'
  location.search = '?page=cards'
  assert.equal(render(useState, 'plan', { location }, resolvePage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'plugin')
})

test('default page storage is scoped to the installation path', () => {
  assert.equal(defaultPageStorageKey('/ui/'), 'predbat-default-page:/')
  assert.equal(defaultPageStorageKey('/ui/theme'), 'predbat-default-page:/')
  assert.equal(defaultPageStorageKey('/api/hassio_ingress/first/ui/'), 'predbat-default-page:/api/hassio_ingress/first/')
  assert.equal(defaultPageStorageKey('/api/hassio_ingress/second/ui/plan'), 'predbat-default-page:/api/hassio_ingress/second/')
  assert.equal(defaultPageStorageKey('/proxy/predbat/ui'), 'predbat-default-page:/proxy/predbat/')
})

test('last page is scoped to the installation and excludes settings and plugins', () => {
  assert.equal(lastPageStorageKey('/ui/plan'), 'predbat-last-page:/')
  assert.notEqual(lastPageStorageKey('/api/hassio_ingress/first/ui/'), lastPageStorageKey('/api/hassio_ingress/second/ui/'))
  assert.equal(shouldRememberPage('plan', pages), true)
  for (const page of ['theme', 'plugin', 'unknown']) assert.equal(shouldRememberPage(page, [...pages, 'theme', 'plugin']), false)
  assert.equal(resolveStartPage('last', 'plan', pages), 'plan')
  assert.equal(resolveStartPage('last', 'unknown', pages), 'dash')
  assert.equal(resolveStartPage('last', 'theme', [...pages, 'theme']), 'dash')
  assert.equal(resolveStartPage('overview', 'plan', pages), 'overview')
})

test('preference is only written when chosen and remains isolated per installation', () => {
  storage.clear()
  const first = defaultPageStorageKey('/api/hassio_ingress/first/ui/')
  const second = defaultPageStorageKey('/api/hassio_ingress/second/ui/')
  assert.equal(readPageSetting(first, ['dash', 'last'], 'dash'), 'dash')
  assert.equal(storage.has(first), false)
  writePageSetting(first, 'last')
  assert.equal(readPageSetting(first, ['dash', 'last'], 'dash'), 'last')
  assert.equal(readPageSetting(second, ['dash', 'last'], 'dash'), 'dash')
  writePageSetting(first, 'invalid')
  assert.equal(readPageSetting(first, ['dash', 'last'], 'dash'), 'dash')
})

test('App saves the visited page and the chosen default under this installation', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const remember = app.match(/  useEffect\(\(\) => \{\n    if \(shouldRememberPage\(currentPage, defaultPages\)\) (.*)\n  \}, \[currentPage, pathname\]\)/)
  const change = app.match(/  const changeDefaultPage = \(page: string\) => \{\n([\s\S]*?)\n  \}\n/)
  assert.ok(remember && change, 'App should remember the page and save the chosen default')
  const written = []
  const context = { shouldRememberPage, lastPageStorageKey, defaultPageStorageKey, writePageSetting: (key, value) => written.push([key, value]), setDefaultPage() {}, defaultPages: pages, pathname: '/api/hassio_ingress/token/ui/' }
  for (const currentPage of ['plan', 'theme', 'plugin']) vm.runInNewContext(`if (shouldRememberPage(currentPage, defaultPages)) ${remember[1]}`, { ...context, currentPage })
  vm.runInNewContext(`(page => {\n${change[1]}\n})('last')`, context)
  assert.deepEqual(written, [['predbat-last-page:/api/hassio_ingress/token/', 'plan'], ['predbat-default-page:/api/hassio_ingress/token/', 'last']])
})

test('only the useful start pages are offered, plus one chosen before the list was shortened', () => {
  const options = ['last', 'dash', 'plan', 'overview', 'charts', 'entity', 'compare', 'log'].map(value => ({ value }))
  const offered = chosen => offeredStartPages(options, chosen).map(({ value }) => value)
  assert.deepEqual(offered('dash'), ['last', 'dash', 'plan', 'overview', 'charts'])
  assert.deepEqual(offered('log'), ['last', 'dash', 'plan', 'overview', 'charts', 'log'])
  assert.ok(offeredStartPages([...options, { value: 'solar' }], 'dash').some(({ value }) => value === 'solar'))
})
