import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/ConfigHelp.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source + '\nexport { helpPlacement }\n', {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 },
}).outputText

function loadHelp() {
  let mode = null
  const body = {}
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module, exports: module.exports, document: { body },
    require(specifier) {
      if (specifier === 'react') return {
        useId: () => 'help-id',
        useRef: () => ({ current: null }),
        useLayoutEffect: () => {},
        useState: () => [mode, next => { mode = typeof next === 'function' ? next(mode) : next }],
      }
      if (specifier === 'react-dom') return { createPortal: (node, container) => ({ node, container }) }
      return require(specifier)
    },
  })
  return {
    body,
    place: module.exports.helpPlacement,
    render: () => module.exports.default({ label: 'Load divergence', description: 'Vary the predicted load.' }),
  }
}

const { place } = loadHelp()
const viewport = { left: 0, top: 0, right: 390, bottom: 844 }

test('help flips below the first row near the top of the viewport', () => {
  const result = place({ left: 250, top: 12, right: 274, bottom: 36 }, viewport, 300, 80)
  assert.equal(result.top, 36)
  assert.equal(result.left, 82)
})

test('help fits above the last row near the bottom of the viewport', () => {
  const result = place({ left: 5, top: 805, right: 29, bottom: 829 }, viewport, 300, 80)
  assert.equal(result.top, 725)
  assert.equal(result.left, 8)
})

test('long help uses the larger side in an offset visual viewport', () => {
  const zoomed = { left: 80, top: 200, right: 380, bottom: 400 }
  const result = place({ left: 240, top: 329, right: 264, bottom: 353 }, zoomed, 284, 300)
  assert.equal(result.left, 88)
  assert.equal(result.top, 208)
  assert.equal(result.maxHeight, 121)
})

test('a partially visible trigger still leaves padding at the viewport edge', () => {
  assert.equal(place({ left: 100, top: -20, right: 124, bottom: 4 }, viewport, 250, 80).top, 8)
  assert.equal(place({ left: 100, top: 840, right: 124, bottom: 864 }, viewport, 250, 80).top, 756)
})

test('mouse help uses a body portal and its description is linked to the button', () => {
  const help = loadHelp()
  const initial = help.render()
  const [button, hidden] = initial.props.children
  assert.equal(button.type, 'button')
  assert.equal(button.props['aria-label'], 'Help for Load divergence')
  assert.equal(button.props['aria-' + 'described' + 'by'], hidden.props.id)
  assert.equal(hidden.props.hidden, true)

  initial.props.onPointerEnter({ pointerType: 'mouse' })
  const open = help.render()
  const portal = open.props.children[1]
  assert.equal(portal.container, help.body)
  assert.equal(portal.node.props.role, 'tooltip')
  assert.equal(portal.node.props.id, hidden.props.id)
  assert.equal(portal.node.props.children, 'Vary the predicted load.')
  open.props.onPointerLeave()
  assert.equal(help.render().props.children[1].props.hidden, true)
})

test('keyboard focus shows help and touch activation toggles it', () => {
  const help = loadHelp()
  const initial = help.render()
  const [button] = initial.props.children
  initial.props.onPointerEnter({ pointerType: 'touch' })
  button.props.onFocus({ currentTarget: { matches: () => false } })
  assert.equal(help.render().props.children[1].props.hidden, true)
  button.props.onClick()
  assert.equal(help.render().props.children[1].node.props.role, 'tooltip')
  button.props.onClick()
  assert.equal(help.render().props.children[1].props.hidden, true)

  button.props.onFocus({ currentTarget: { matches: (selector) => selector === ':focus-visible' } })
  assert.equal(help.render().props.children[1].node.props.role, 'tooltip')
  button.props.onBlur()
  assert.equal(help.render().props.children[1].props.hidden, true)
})
