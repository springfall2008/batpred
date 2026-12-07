import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/uiNavigation.ts', import.meta.url), 'utf8')
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText

function navigate(current, href, options = {}) {
  let prevented = false, pushed, dispatched
  const link = { href, target: options.linkTarget ?? '', hasAttribute: name => name === 'download' && !!options.download }
  const event = { button: 0, target: { closest: () => link }, preventDefault: () => { prevented = true }, ...options }
  const window = { location: { href: current }, history: { pushState: (_state, _title, url) => { pushed = url } }, dispatchEvent: event => { dispatched = event.type } }
  const module = { exports: {} }
  vm.runInNewContext(code, { module, exports: module.exports, URL, window, PopStateEvent: class { constructor(type) { this.type = type } } })
  module.exports.navigatePlanPage(event)
  return { prevented, pushed, dispatched }
}

test('plan navigation stays within the ingress base and updates browser history', () => {
  const base = 'https://example.test/api/hassio_ingress/token/ui/'
  assert.deepEqual(navigate(base + 'dash', base + 'plan'), { prevented: true, pushed: base + 'plan', dispatched: 'popstate' })
  assert.deepEqual(navigate(base + 'plan', base + 'charts'), { prevented: true, pushed: base + 'charts', dispatched: 'popstate' })
  assert.deepEqual(navigate(base + 'plan', base + 'plan'), { prevented: true, pushed: undefined, dispatched: undefined })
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
