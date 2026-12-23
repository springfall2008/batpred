import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const require = createRequire(import.meta.url)

function load(path, stubs = {}) {
  const compiled = ts.transpileModule(fs.readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module, exports: module.exports, URLSearchParams,
    window: { location: { pathname: '/ui/dash', search: '' }, matchMedia: () => ({ matches: false }) },
    localStorage: { getItem: () => 'light' },
    require(specifier) {
      if (specifier in stubs) return stubs[specifier]
      if (specifier === '../utils/uiNavigation') return load('../src/utils/uiNavigation.ts')
      if (specifier === '../utils/defaultPage') return load('../src/utils/defaultPage.ts')
      if (/\.(css|png)$/.test(specifier)) return {}
      return require(specifier)
    }
  })
  return module.exports
}

const Modal = ({ title, children, footer }) => React.createElement('div', { 'data-title': title }, children, footer)
const restart = load('../src/utils/restart.ts')
const dialog = load('../src/components/RestartDialog.tsx', { './Modal': { __esModule: true, default: Modal }, '../utils/restart': restart })

test('restart posts to the existing restart endpoint and reports success', async () => {
  const calls = []
  const message = await restart.requestRestart(async (url, init) => {
    calls.push([url, init.method])
    return { ok: true, status: 200, json: async () => ({ success: true }) }
  })
  assert.deepEqual(calls, [['../api/restart', 'POST']])
  assert.match(message, /Restart initiated/)
  const backend = fs.readFileSync(new URL('../../apps/predbat/web.py', import.meta.url), 'utf8')
  assert.ok(backend.includes('app.router.add_post("/api/restart", self.html_restart)'))
})

test('restart surfaces the server error message', async () => {
  await assert.rejects(
    restart.requestRestart(async () => ({ ok: false, status: 500, json: async () => ({ success: false, message: 'boom' }) })),
    /boom/
  )
})

test('restart dialog asks for confirmation before restarting', () => {
  const html = renderToStaticMarkup(React.createElement(dialog.default, { onClose() {} }))
  assert.match(html, /data-title="Restart Predbat"/)
  assert.match(html, /Are you sure you want to restart Predbat\?/)
  assert.match(html, />Cancel<\/button>/)
  assert.match(html, />Restart<\/button>/)
})

test('System menu offers Restart Predbat as a button, not a link', () => {
  const navigation = load('../src/components/AppNavigation.tsx', {
    react: { useState: initial => [typeof initial === 'function' ? initial() : initial, () => {}], useEffect: () => {} },
    './RestartDialog': { default: () => null },
    './theme': { readThemePreference: value => value, resolveTheme: () => 'light', getNextThemePreference: () => 'dark' }
  })
  const tree = navigation.default({ collapsed: false, layout: 'side', onCollapsedChange() {}, onLayoutChange() {}, planStatus: 'ready', batterySoc: null, chatEnabled: false, version: '' })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const system = nodes(tree).find(node => node.type === 'details' && node.key === 'System')
  const restart = nodes(system).find(node => node.props?.className?.includes('navigation-item-button'))
  assert.equal(restart.type, 'button')
  assert.ok(nodes(restart).some(node => node.props?.children === 'Restart Predbat'))
  assert.ok(!nodes(tree).some(node => node.type === 'a' && node.props?.href === '#restart'))
})

test('a failed restart keeps Restart available so it can be retried, and success offers Close', async () => {
  let states = [], cursor = 0
  const react = { useState(initial) { const index = cursor++; if (!(index in states)) states[index] = initial; return [states[index], value => { states[index] = value }] } }
  let outcome = Promise.reject(new Error('boom'))
  outcome.catch(() => {})
  const stubs = { react, './Modal': { __esModule: true, default: Modal }, '../utils/restart': { requestRestart: () => outcome } }
  const Dialog = load('../src/components/RestartDialog.tsx', stubs).default
  const render = () => { cursor = 0; return renderToStaticMarkup(React.createElement(() => Dialog({ onClose() {} }))) }
  const click = async label => {
    cursor = 0
    const tree = Dialog({ onClose() {} })
    const buttons = [tree.props.footer].flat(Infinity).flatMap(node => node?.type === React.Fragment ? [node.props.children].flat() : [node])
    await buttons.find(button => button.props.children === label).props.onClick()
  }

  await click('Restart')
  let html = render()
  // The error comes from this realm, not the vm one, so instanceof Error is false there and the generic text shows
  assert.match(html, /role="alert"[^>]*>Restart failed/)
  assert.match(html, />Restart<\/button>/)
  assert.doesNotMatch(html, />Close<\/button>/)

  outcome = Promise.resolve('Restart initiated. Predbat will restart shortly.')
  await click('Restart')
  html = render()
  assert.match(html, /role="status"[^>]*>Restart initiated/)
  assert.match(html, />Close<\/button>/)
  assert.doesNotMatch(html, />Restart<\/button>/)
})

test('clicking Restart Predbat in the System menu opens the restart dialog and closes the top-bar dropdown', () => {
  for (const layout of ['side', 'horizontal']) {
    let states = [], cursor = 0
    const react = {
      useState(initial) {
        const index = cursor++
        if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial
        return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value }]
      },
      useEffect: () => {}
    }
    const RestartDialog = () => null
    const navigation = load('../src/components/AppNavigation.tsx', {
      react,
      './RestartDialog': { __esModule: true, default: RestartDialog },
      './theme': { readThemePreference: value => value, resolveTheme: () => 'light', getNextThemePreference: () => 'dark' }
    })
    const render = () => { cursor = 0; return navigation.default({ collapsed: false, layout, onCollapsedChange() {}, onLayoutChange() {}, planStatus: 'ready', batterySoc: null, chatEnabled: false, version: '' }) }
    const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]

    let tree = render()
    assert.ok(!nodes(tree).some(node => node.type === RestartDialog), `${layout}: dialog starts closed`)
    const restart = nodes(tree).find(node => node.props?.className?.includes('navigation-item-button'))
    const removed = []
    restart.props.onClick({ currentTarget: { closest: () => ({ removeAttribute: name => removed.push(name) }) } })

    tree = render()
    assert.ok(nodes(tree).some(node => node.type === RestartDialog), `${layout}: clicking opens the dialog`)
    assert.deepEqual(removed, layout === 'horizontal' ? ['open'] : [], `${layout}: only the top-bar dropdown is closed`)
  }
})
