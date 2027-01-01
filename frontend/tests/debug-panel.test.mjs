import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/DebugPanel.tsx', import.meta.url), 'utf8')
const loaded = runTs(source, {
  require(specifier) { return specifier.endsWith('.css') || specifier === './RestartDialog' || specifier === './Modal' ? { __esModule: true, default: () => null } : require(specifier) }
})

test('debug history downloads recent snapshots from the registered backend route', () => {
  const html = renderToStaticMarkup(React.createElement(loaded.default, { planData: {}, statusData: {}, powerFlowData: null }))
  const href = html.match(/href="([^"]*debug_history[^"]*)"/)?.[1]
  assert.equal(href, '../debug_history_download_recent')
  assert.match(html, /Download recent debug snapshots/)
  assert.match(html, /Download recent<\/a>/)
  assert.doesNotMatch(html, /Download all/)
  const backend = fs.readFileSync(new URL('../../apps/predbat/web.py', import.meta.url), 'utf8')
  for (const base of ['https://example.test/ui/dash', 'https://example.test/api/hassio_ingress/example/ui/dash']) {
    const url = new URL(href, base)
    assert.ok(url.pathname.endsWith('/debug_history_download_recent'))
    assert.ok(backend.includes('app.router.add_get("/debug_history_download_recent", self.html_debug_history_download_recent)'))
  }
})

test('debug panel has no Debug switch, and the dashboard always shows the panel', () => {
  // switch.predbat_debug_enable is a developer tool, not a dashboard control
  for (const debug_enable of [true, false]) {
    const html = renderToStaticMarkup(React.createElement(loaded.default, { planData: {}, statusData: { debug_enable }, powerFlowData: null }))
    assert.doesNotMatch(html, /type="checkbox"/)
    assert.doesNotMatch(html, /Debug logging/)
  }
  const app = fs.readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8')
  assert.match(app, /\n\s*<DebugPanel\n/)
  assert.doesNotMatch(app, /debug_enable\s*&&/)
  assert.doesNotMatch(app, /updateControl\('debug_enable'/)
})

test('raw API data is not stringified while its sections are closed', () => {
  const planData = { toJSON() { throw new Error('plan data was stringified while closed') } }
  const html = renderToStaticMarkup(React.createElement(loaded.default, { planData, statusData: {}, powerFlowData: null }))
  assert.match(html, /Raw API data/)
  assert.doesNotMatch(html, /<pre>/)
  // The sub-sections mount only while Raw API data is open, so collapsing it unmounts one left expanded inside
  assert.doesNotMatch(html, /Plan API/)
  assert.match(source, /onToggle=\{\(event\) => setApiDataOpen\(event\.currentTarget\.open\)\}/)
  assert.match(source, /\{filesOpen && apiDataOpen && \(/)
})

test('the Debug panel starts with only Restart, and keeps the files behind Debug files', () => {
  const html = renderToStaticMarkup(React.createElement(loaded.default, { planData: {}, statusData: {}, powerFlowData: null }))
  const [shown, files] = html.split('<details class="debug-files">')
  assert.match(shown, /Restart Predbat/)
  assert.doesNotMatch(shown, /apps\.yaml|predbat\.log/)
  assert.match(files, /^<summary class="button">.*Debug files<\/summary>.*apps\.yaml.*predbat\.log.*Raw API data/s)
  assert.match(source, /onToggle=\{\(event\) => setFilesOpen\(event\.currentTarget\.open\)\}/)
})

test('the Debug panel Restart opens the shared restart dialog instead of window.confirm', () => {
  let states = [], cursor = 0
  const react = { useState(initial) { const index = cursor++; if (!(index in states)) states[index] = initial; return [states[index], value => { states[index] = value }] } }
  const RestartDialog = () => null
  const Panel = runTs(source, {
    window: { confirm: () => { throw new Error('window.confirm should not be used for restart') } },
    require(specifier) {
      if (specifier === 'react') return react
      if (specifier === './RestartDialog') return { __esModule: true, default: RestartDialog }
      if (specifier === './Modal') return { __esModule: true, default: () => null }
      return specifier.endsWith('.css') ? {} : require(specifier)
    }
  }).default
  const props = { planData: {}, statusData: {}, powerFlowData: null }
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const render = () => { cursor = 0; return nodes(Panel(props)) }

  assert.ok(!render().some(node => node.type === RestartDialog))
  render().find(node => node.type === 'button' && [node.props.children].flat(Infinity).includes('Restart')).props.onClick()
  const dialog = render().find(node => node.type === RestartDialog)
  assert.ok(dialog)
  dialog.props.onClose()
  assert.ok(!render().some(node => node.type === RestartDialog))
})

test('apps.yaml downloads ask masked or with credentials in a dialog, and Cancel downloads nothing', () => {
  const states = []
  let cursor = 0
  const react = { useState(initial) { const index = cursor++; if (!(index in states)) states[index] = initial; return [states[index], value => { states[index] = value }] } }
  const Modal = () => null
  const window = { location: { href: '' }, confirm: () => { throw new Error('window.confirm should not be used for apps.yaml') } }
  const panelModule = runTs(source, {
    window,
    require(specifier) {
      if (specifier === 'react') return react
      if (specifier === './Modal') return { __esModule: true, default: Modal }
      if (specifier === './RestartDialog') return { __esModule: true, default: () => null }
      return specifier.endsWith('.css') ? {} : require(specifier)
    }
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children, node.props?.footer].flat(Infinity).flatMap(nodes)]
  const render = () => { cursor = 0; return nodes(panelModule.default({ planData: {}, statusData: {}, powerFlowData: null })) }
  const button = label => render().find(node => node.type === 'button' && [node.props.children].flat(Infinity).includes(label))
  const modal = () => render().find(node => node.type === Modal)

  button('Live').props.onClick()
  assert.equal(modal().props.title, 'Download apps.yaml')
  assert.equal(window.location.href, '', 'nothing downloads until a choice is made')
  button('Masked').props.onClick()
  assert.equal(window.location.href, '../debug_apps_live?masked=1')
  assert.equal(modal(), undefined)

  button('File').props.onClick()
  button('With credentials').props.onClick()
  assert.equal(window.location.href, '../debug_apps?masked=0')

  window.location.href = ''
  button('Live').props.onClick()
  button('Cancel').props.onClick()
  assert.equal(window.location.href, '')
  assert.equal(modal(), undefined)
})
