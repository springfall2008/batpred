import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

const ConfirmDialog = () => null

/** The page with a stand-in for CodeMirror that holds one document. */
async function editorPage() {
  const hooks = fakeHooks()
  const listeners = new Set()
  const saves = []
  let onChange, doc = '', file = { content: 'a: 1', checksum: 'one' }
  class EditorView {
    static theme() {}
    static contentAttributes = { of() {} }
    static updateListener = { of(listener) { onChange = listener } }
    constructor({ state }) { doc = state.doc }
    state = { doc: { toString: () => doc } }
    dispatch() {}
    destroy() {}
  }
  const { default: AppsEditorPage } = loadTs(new URL('../src/pages/AppsEditorPage.tsx', import.meta.url), {
    Error, Promise, JSON,
    window: { addEventListener: (name, handler) => listeners.add(handler), removeEventListener: (name, handler) => listeners.delete(handler) },
    document: { documentElement: { dataset: {} } },
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: (url, options) => options.method
      ? new Promise(resolve => saves.push({ body: JSON.parse(options.body), reply: (ok, result) => resolve({ ok, status: ok ? 200 : 409, json: async () => result }) }))
      : Promise.resolve({ ok: true, json: async () => url.endsWith('apps_yaml') ? file : url.endsWith('schema') ? {} : [] }),
    mocks: {
      react: { ...hooks.react, useRef: initial => { const ref = hooks.react.useRef(initial); if (initial === null) ref.current ??= {}; return ref } },
      codemirror: { basicSetup: [] },
      '/state': { EditorState: { create: options => options, tabSize: { of() {} } }, Compartment: class { of() {} reconfigure() {} } },
      '/view': { EditorView, hoverTooltip() {}, keymap: { of() {} } },
      '/commands': {},
      '/lang-yaml': { yaml() {}, yamlLanguage: { data: { of() {} } } },
      '/language': { indentUnit: { of() {} }, HighlightStyle: { define() {} }, syntaxHighlighting() {} },
      'theme-one-dark': { oneDarkHighlightStyle: { specs: [] } },
      '/lint': { linter() {} },
      'codemirror-json-schema': { stateExtensions() {} },
      'codemirror-json-schema/yaml': { yamlSchemaHover() {} },
      '/appsEditor': { createAppsYamlLinter: () => () => [], createAppsYamlCompletion() {} },
      '/appsSchema': { addEntitySuggestions: schema => schema },
      '/ConfirmDialog': { __esModule: true, default: ConfirmDialog }
    }
  })
  const render = () => { hooks.begin(); const tree = AppsEditorPage(); hooks.flush(); return tree }
  const page = {
    saves,
    listeners,
    setFile(next) { file = next },
    doc: () => doc,
    text: () => { render(); return text(render()) },
    type(value) { doc = value; onChange({ docChanged: true, state: { doc: { toString: () => doc } } }) },
    /** Press a button in the page, then the button that confirms it. */
    async press(label) {
      render()
      nodes(render()).find(node => node.type === 'button' && text(node) === label).props.onClick()
      const dialog = nodes(render()).find(node => node.type === ConfirmDialog)
      dialog.props.onClose()
      dialog.props.onConfirm()
      await settle()
    }
  }
  render()
  await settle()
  page.text()
  return page
}

test('typing during a save stays unsaved, and the next save sends the new checksum', async () => {
  const page = await editorPage()
  assert.match(page.text(), /No unsaved changes/)
  page.type('a: 2')
  await page.press('Save')
  page.type('a: 3')
  page.saves[0].reply(true, { checksum: 'two' })
  await settle()
  assert.match(page.text(), /Unsaved changes.*saved/)
  assert.equal(page.doc(), 'a: 3')
  await page.press('Save')
  assert.deepEqual(page.saves.map(save => save.body), [{ content: 'a: 2', checksum: 'one' }, { content: 'a: 3', checksum: 'two' }])
  page.saves[1].reply(true, { checksum: 'three' })
  await settle()
  assert.match(page.text(), /No unsaved changes/)
})

test('leaving is questioned only while there are unsaved changes', async () => {
  const page = await editorPage()
  assert.equal(page.listeners.size, 0)
  page.type('a: 2')
  page.text()
  let prevented = 0
  page.listeners.forEach(listener => listener({ preventDefault() { prevented++ } }))
  assert.equal(prevented, 1)
  page.type('a: 1')
  page.text()
  assert.equal(page.listeners.size, 0)
})

test('Revert loads the file again and clears the message about it having changed', async () => {
  const page = await editorPage()
  page.type('a: 2')
  await page.press('Save')
  page.saves[0].reply(false, { error: 'apps.yaml changed on disk' })
  await settle()
  assert.match(page.text(), /Unsaved changes.*changed on disk/)
  page.setFile({ content: 'a: 9', checksum: 'nine' })
  await page.press('Revert')
  assert.doesNotMatch(page.text(), /changed on disk/)
  assert.match(page.text(), /No unsaved changes/)
  assert.equal(page.doc(), 'a: 9')
})
