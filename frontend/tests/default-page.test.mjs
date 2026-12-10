import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/defaultPage.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText
const module = { exports: {} }
vm.runInNewContext(code, { module, exports: module.exports, URLSearchParams })
const { defaultPageStorageKey, pageFromLink, resolveCurrentPage } = module.exports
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
  const render = new Function('useState', 'defaultPage', 'window', 'resolveCurrentPage', 'defaultPages', `${lines[0]}return currentPage`)
  const allowed = [...pages, 'theme']
  const location = { pathname: '/ui/', search: '' }
  let initialValue
  const useState = initialise => [initialValue ??= initialise()]

  assert.equal(render(useState, 'theme', { location }, resolveCurrentPage, allowed), 'theme')
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed), 'theme')
  assert.equal(render(initialise => [initialise()], 'plan', { location }, resolveCurrentPage, allowed), 'plan')
  location.pathname = '/ui/charts'
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed), 'charts')
  location.pathname = '/ui/plugin'
  location.search = '?page=cards'
  assert.equal(render(useState, 'plan', { location }, resolveCurrentPage, allowed), 'plugin')
})

test('default page storage is scoped to the installation path', () => {
  assert.equal(defaultPageStorageKey('/ui/'), 'predbat-default-page:/')
  assert.equal(defaultPageStorageKey('/ui/theme'), 'predbat-default-page:/')
  assert.equal(defaultPageStorageKey('/api/hassio_ingress/first/ui/'), 'predbat-default-page:/api/hassio_ingress/first/')
  assert.equal(defaultPageStorageKey('/api/hassio_ingress/second/ui/plan'), 'predbat-default-page:/api/hassio_ingress/second/')
  assert.equal(defaultPageStorageKey('/proxy/predbat/ui'), 'predbat-default-page:/proxy/predbat/')
})
