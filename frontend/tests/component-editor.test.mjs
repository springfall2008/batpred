import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/ComponentEditor.tsx', import.meta.url), 'utf8')
const utilsSource = fs.readFileSync(new URL('../src/utils/componentConfig.ts', import.meta.url), 'utf8')
const utils = { exports: {} }
vm.runInNewContext(ts.transpileModule(utilsSource, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, { module: utils, exports: utils.exports, isFinite })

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
  const module = { exports: {} }
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, {
    module, exports: module.exports, Error, Object, String, Boolean, JSON, encodeURIComponent,
    fetch(url, options) { return new Promise(resolve => requests.push({ url, body: options?.body, resolve })) },
    require(specifier) {
      if (specifier === 'react') return hooks
      if (specifier.endsWith('.css')) return {}
      if (specifier.endsWith('/ConfirmDialog')) return { __esModule: true, default: ConfirmDialog }
      if (specifier.endsWith('/Modal')) return { __esModule: true, default: Modal }
      if (specifier.endsWith('/componentConfig')) return utils.exports
      return require(specifier)
    }
  })
  const nodes = node => !node || typeof node !== 'object' ? [] : [node, ...[node.props?.children].flat(Infinity).flatMap(nodes)]
  const text = node => typeof node === 'string' || typeof node === 'number' ? String(node) : [node?.props?.children].flat(Infinity).map(child => child ? text(child) : '').join('')
  const render = () => {
    cursor = 0
    tree = module.exports.default({ componentId: 'wallbox', componentName: 'Wallbox Charger', onClose() { closed.count++ }, onSaved() {} })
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

const arg = (config_key, extra = {}) => ({ config_key, type: 'text', required: false, required_or: false, secret: false, current_value: null, default: null, ...extra })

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
