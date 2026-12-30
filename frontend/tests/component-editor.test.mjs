import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { runTs } from './load-ts.mjs'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/ComponentEditor.tsx', import.meta.url), 'utf8')
const utilsSource = fs.readFileSync(new URL('../src/utils/componentConfig.ts', import.meta.url), 'utf8')
const utils = runTs(utilsSource, { isFinite })

// Stand-in for the dialog shell, so the tree holds the editor's own content
function Modal() { return null }
function ConfirmDialog() { return null }

function componentEditor() {
  const slots = [], effects = [], requests = []
  const closed = { count: 0 }
  let cursor = 0, tree
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], next => { slots[index] = typeof next === 'function' ? next(slots[index]) : next }]
    },
    useCallback(callback) { return callback },
    useEffect(effect) { if (!tree) effects.push(effect) }
  }
  const loaded = runTs(source, {
    Error, Object, String, Boolean, JSON, encodeURIComponent,
    fetch(url, options) { return new Promise(resolve => requests.push({ url, body: options?.body, resolve })) },
    require(specifier) {
      if (specifier === 'react') return hooks
      if (specifier.endsWith('.css')) return {}
      if (specifier.endsWith('/ConfirmDialog')) return { __esModule: true, default: ConfirmDialog }
      if (specifier.endsWith('/Modal')) return { __esModule: true, default: Modal }
      if (specifier.endsWith('/componentConfig')) return utils
      return require(specifier)
    }
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const text = node => typeof node === 'string' || typeof node === 'number' ? String(node) : [node?.props?.children].flat(Infinity).map(child => child ? text(child) : '').join('')
  const render = () => {
    cursor = 0
    tree = loaded.default({ componentId: 'wallbox', componentName: 'Wallbox Charger', onClose() { closed.count++ }, onSaved() {} })
    effects.splice(0).forEach(effect => effect())
    return nodes(tree)
  }
  render()
  return {
    closed,
    requests,
    nodes: render,
    text: () => { render(); return text(tree) },
    async respond(index, data) {
      requests[index].resolve({ ok: true, status: 200, json: async () => data })
      await new Promise(resolve => setImmediate(resolve))
      render()
    }
  }
}

const arg = (config_key, extra = {}) => ({ config_key, type: 'text', required: false, required_or: false, secret: false, current_value: null, default: null, options: null, ...extra })

test('a setting the registry marks secret is masked, whatever its name', async () => {
  const editor = componentEditor()
  await editor.respond(0, {
    success: true, component_name: 'wallbox', display_name: 'Wallbox Charger',
    args: [arg('wallbox_username', { secret: true, current_value: 'someone@example.com' }), arg('wallbox_api_key_label', { current_value: 'visible' })]
  })
  const inputs = Object.fromEntries(editor.nodes().filter(node => node.type === 'input').map(node => [node.props['aria-label'], node.props]))
  assert.equal(inputs.wallbox_username.type, 'password')
  assert.equal(inputs.wallbox_username.autoComplete, 'new-password')
  assert.equal(inputs.wallbox_api_key_label.type, 'text')
})

test('a secret setting never shows a default; other settings do', async () => {
  const editor = componentEditor()
  await editor.respond(0, {
    success: true, component_name: 'ha', display_name: 'Home Assistant Interface',
    args: [arg('ha_key', { secret: true, default: 'supervisor-token-value' }), arg('ha_url', { default: 'http://supervisor/core' })]
  })
  const text = editor.text()
  assert.ok(!text.includes('supervisor-token-value'))
  assert.ok(text.includes('http://supervisor/core'))
})

test('saving and closing with edits ask in a dialog, and only its confirm button goes ahead', async () => {
  const editor = componentEditor()
  await editor.respond(0, { success: true, component_name: 'wallbox', display_name: 'Wallbox Charger', args: [arg('wallbox_username', { required: true, current_value: 'old' })] })
  const dialog = () => editor.nodes().find(node => node.type === ConfirmDialog)
  const shell = () => editor.nodes().find(node => node.type === Modal).props
  editor.nodes().find(node => node.type === 'input').props.onChange({ target: { value: 'new' } })

  shell().onClose()
  assert.equal(editor.closed.count, 0)
  dialog().props.onClose()
  assert.equal(dialog(), undefined)
  shell().onClose()
  dialog().props.onConfirm()
  assert.equal(editor.closed.count, 1)
  dialog().props.onClose()

  editor.nodes()
  shell().footer.props.children[1].props.onClick()
  assert.equal(editor.requests.length, 1)
  assert.match(editor.text(), /Predbat will restart automatically/)
  dialog().props.onConfirm()
  assert.equal(editor.requests[1].url, '../component_config_save')
  assert.deepEqual(JSON.parse(editor.requests[1].body).changes, { wallbox_username: 'new' })
})

test('a setting with fixed choices is a dropdown, and keeps a value that is not one of them', async () => {
  const editor = componentEditor()
  await editor.respond(0, {
    success: true, component_name: 'solax', display_name: 'SolaX',
    args: [arg('solax_region', { options: ['eu', 'us', 'cn'], current_value: 'eu' }), arg('kraken_provider', { options: ['edf', 'eon'], current_value: 'other' }), arg('fox_auth_method', { options: ['api_key', 'oauth'] })]
  })
  const selects = () => Object.fromEntries(editor.nodes().filter(node => node.type === 'select').map(node => [node.props['aria-label'], node]))
  const values = node => [node.props.children].flat(Infinity).map(option => option.props.value)
  assert.deepEqual(values(selects().solax_region), ['', 'eu', 'us', 'cn'])
  assert.deepEqual(values(selects().kraken_provider), ['', 'other', 'edf', 'eon'])
  assert.equal(selects().fox_auth_method.props.value, '')
  selects().solax_region.props.onChange({ target: { value: 'us' } })
  selects().kraken_provider.props.onChange({ target: { value: '' } })
  editor.nodes().find(node => node.props.title === 'Edit Wallbox Charger').props.footer.props.children[1].props.onClick()
  editor.nodes().find(node => node.type === ConfirmDialog).props.onConfirm()
  assert.deepEqual(JSON.parse(editor.requests[1].body), { component_name: 'wallbox', changes: { solax_region: 'us' }, deletions: ['kraken_provider'] })
})

test('an on/off setting is a toggle', async () => {
  const editor = componentEditor()
  await editor.respond(0, { success: true, component_name: 'wallbox', display_name: 'Wallbox Charger', args: [arg('wallbox_automatic', { type: 'boolean', current_value: true })] })
  const toggle = editor.nodes().find(node => node.props?.role === 'switch')
  assert.equal(toggle.props['aria-label'], 'wallbox_automatic')
  assert.equal(toggle.props.checked, true)
})
