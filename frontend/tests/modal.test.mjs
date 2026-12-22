import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes } from './load-ts.mjs'

function modal() {
  const hooks = fakeHooks()
  const calls = []
  const element = { showModal() { calls.push('showModal') }, focus() { calls.push('focus') }, close() { calls.push('close') } }
  const react = { ...hooks.react, useRef: initial => { const ref = hooks.react.useRef(initial); ref.current = element; return ref } }
  const { default: Modal } = loadTs(new URL('../src/components/Modal.tsx', import.meta.url), { mocks: { react } })
  return {
    calls,
    unmount: hooks.unmount,
    render(onClose) { hooks.begin(); const tree = Modal({ title: 'Edit', onClose, children: null }); hooks.flush(); return tree }
  }
}

test('the dialog opens as a modal and takes focus once, and closes on unmount so focus returns', () => {
  const dialog = modal()
  for (let count = 0; count < 3; count++) assert.equal(dialog.render(() => {}).type, 'dialog')
  assert.deepEqual(dialog.calls, ['showModal', 'focus'])
  dialog.unmount()
  assert.deepEqual(dialog.calls, ['showModal', 'focus', 'close'])
})

test('Escape asks the latest onClose and stops the browser hiding a dialog its owner keeps open', () => {
  const dialog = modal()
  const closed = []
  let prevented = 0
  const preventDefault = () => { prevented++ }
  dialog.render(() => closed.push('first'))
  const { onKeyDown, onCancel, onMouseDown } = dialog.render(() => closed.push('second')).props
  onKeyDown({ key: 'Enter', preventDefault })
  assert.equal(closed.length + prevented, 0)
  onKeyDown({ key: 'Escape', preventDefault })
  onCancel({ target: 1, currentTarget: 1, preventDefault })
  assert.equal(prevented, 2)
  onMouseDown({ target: 1, currentTarget: 2 })
  assert.deepEqual(closed, ['second', 'second'])
  onMouseDown({ target: 1, currentTarget: 1 })
  assert.equal(closed.length, 3)
})

test('a confirmation closes and runs its action, and nothing uses window.confirm', () => {
  const Modal = () => null
  const { default: ConfirmDialog } = loadTs(new URL('../src/components/ConfirmDialog.tsx', import.meta.url), { mocks: { './Modal': { __esModule: true, default: Modal } } })
  const calls = []
  const tree = ConfirmDialog({ title: 'Save', confirmLabel: 'Save', onConfirm: () => calls.push('confirm'), onClose: () => calls.push('close'), children: null })
  const [cancel, confirm] = nodes(tree.props.footer).filter(node => node.type === 'button')
  cancel.props.onClick()
  assert.deepEqual(calls, ['close'])
  confirm.props.onClick()
  assert.deepEqual(calls, ['close', 'close', 'confirm'])

  const source = new URL('../src/', import.meta.url)
  for (const file of fs.readdirSync(source, { recursive: true }).filter(name => /\.tsx?$/.test(name))) {
    assert.doesNotMatch(fs.readFileSync(new URL(file, source), 'utf8'), /window\.confirm\([^)]/, file)
  }
})
