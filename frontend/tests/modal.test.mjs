import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/components/Modal.tsx', import.meta.url), 'utf8')

// Render Modal through stub hooks that run an effect only when its dependencies change, as React does
function modal() {
  const refs = [], effects = [], listeners = {}
  let cursor = 0, focusCount = 0
  const dialog = { focus() { focusCount++ } }
  const hooks = {
    useRef(initial) {
      const index = cursor++
      if (!(index in refs)) refs[index] = { current: index === 0 ? dialog : initial }
      return refs[index]
    },
    useEffect(effect, deps) {
      const index = cursor++
      const previous = effects[index]
      const changed = !previous || !deps || deps.length !== previous.deps.length || deps.some((dep, position) => !Object.is(dep, previous.deps[position]))
      if (changed) {
        previous?.cleanup?.()
        effects[index] = { deps, cleanup: effect() }
      }
    }
  }
  const module = { exports: {} }
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, {
    module, exports: module.exports,
    window: { addEventListener(type, listener) { listeners[type] = listener }, removeEventListener(type) { delete listeners[type] } },
    require(specifier) {
      if (specifier === 'react') return hooks
      if (specifier.endsWith('.css')) return {}
      return require(specifier)
    }
  })
  return {
    render(onClose) { cursor = 0; module.exports.default({ title: 'Edit', onClose, children: null }) },
    press(key) { listeners.keydown?.({ key }) },
    get focusCount() { return focusCount }
  }
}

test('the dialog takes focus once, not again when its onClose changes', () => {
  const dialog = modal()
  dialog.render(() => {})
  dialog.render(() => {})
  dialog.render(() => {})
  assert.equal(dialog.focusCount, 1)
})

test('Escape calls the latest onClose', () => {
  const dialog = modal()
  const calls = []
  dialog.render(() => calls.push('first'))
  dialog.render(() => calls.push('second'))
  dialog.press('Escape')
  dialog.press('Enter')
  assert.deepEqual(calls, ['second'])
})
