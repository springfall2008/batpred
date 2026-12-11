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
const { defaultPageStorageKey, lastPageStorageKey, pageFromLink, readPageSetting, resolveCurrentPage, resolveStartPage, shouldRememberPage, writePageSetting } = module.exports
const pages = ['dash', 'plan', 'overview', 'charts', 'entity', 'cards']

test('navigation links supply internal page identifiers', () => {
  assert.equal(pageFromLink('./plan'), 'plan')
  assert.equal(pageFromLink('./dash?page=entity'), 'entity')
  assert.equal(pageFromLink('../?ui=classic'), null)
  assert.equal(pageFromLink('https://example.com'), null)
})

test('bare URLs use a validated preference, including under ingress', () => {
  for (const path of ['/ui/', '/ui', '/api/hassio_ingress/token/ui/']) {
    assert.equal(resolveCurrentPage(path, '', 'plan', pages), 'plan')
    assert.equal(resolveCurrentPage(path, '', 'overview', pages), 'overview')
    assert.equal(resolveCurrentPage(path, '', 'invalid', pages), 'dash')
  }
})

test('explicit paths and query links override the preference', () => {
  assert.equal(resolveCurrentPage('/ui/charts', '', 'plan', pages), 'charts')
  assert.equal(resolveCurrentPage('/api/hassio_ingress/token/ui/', '?page=entity', 'plan', pages), 'entity')
  assert.equal(resolveCurrentPage('/ui/plan', '?page=cards', 'overview', pages), 'cards')
  assert.equal(resolveCurrentPage('/ui/plugin', '?page=cards&id=example', 'plan', pages), 'plugin')
})

test('changing the preference keeps the current page until the next load', () => {
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  const lines = app.match(/  const \[initialDefaultPage\] = .*\n  const currentPage = .*\n/)
  assert.ok(lines, 'App should capture the initial preference before resolving the page')
  const render = new Function('useState', 'defaultPage', 'window', 'resolveCurrentPage', 'defaultPages', 'resolveStartPage', 'readPageSetting', 'lastPageStorageKey', 'pathname', `${lines[0]}return currentPage`)
  const allowed = [...pages, 'theme']
  const location = { pathname: '/ui/', search: '' }
  let initialValue
  const useState = initialise => [initialValue ??= initialise()]

  assert.equal(render(useState, 'theme', { location }, resolveCurrentPage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'theme')
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'theme')
  assert.equal(render(initialise => [initialise()], 'plan', { location }, resolveCurrentPage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'plan')
  location.pathname = '/ui/charts'
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'charts')
  location.pathname = '/ui/plugin'
  location.search = '?page=cards'
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed, resolveStartPage, readPageSetting, lastPageStorageKey, location.pathname), 'plugin')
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
