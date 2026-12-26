import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { fakeHooks, runTs, settle } from './load-ts.mjs'

const table = fs.readFileSync(new URL('../src/components/PlanTable.tsx', import.meta.url), 'utf8')
const source = table.match(/function returnFocus[\s\S]*?\n\}\n/)[0] + table.match(/function useCellEditor[\s\S]*?\n\}\n/)[0]

function cell(isPast = false) {
  const hooks = fakeHooks()
  const keyListeners = new Set()
  const body = {}
  const document = {
    body, activeElement: body, hasFocus: () => true,
    addEventListener: (type, listener) => { if (type === 'keydown') keyListeners.add(listener) },
    removeEventListener: (_type, listener) => keyListeners.delete(listener)
  }
  const calls = []
  let reply
  const { useCellEditor } = runTs(`${source}\nexport { useCellEditor }`, {
    ...hooks.react, Error, String,
    flushSync: callback => callback(),
    document,
    buildOverrideForm: () => new FormData(),
    fetch: () => new Promise(resolve => { reply = (success = true) => resolve({ ok: success, json: async () => ({ success }) }) })
  })
  return {
    calls,
    document,
    escape: () => keyListeners.forEach(listener => listener({ key: 'Escape' })),
    render(open) {
      hooks.begin()
      const editor = useCellEditor({ row: { time: '' }, isPast, open, onToggle: () => calls.push('toggle'), onClose: () => calls.push('close'), onOverrideSubmitted: () => calls.push('submitted'), onSaveFailed: message => calls.push(message), subject: 'rate' })
      hooks.flush()
      return editor
    },
    async reply(success) { reply(success); await settle() }
  }
}

test('a finished save closes its own box, not another one opened meanwhile', async () => {
  const kept = cell()
  void kept.render(true).sendOverride('Set Import', 5)
  await kept.reply()
  assert.deepEqual(kept.calls, ['close', 'submitted'])

  const left = cell()
  void left.render(true).sendOverride('Set Import', 5)
  left.render(false)
  await left.reply()
  assert.deepEqual(left.calls, ['submitted'])

  // With its box closed, a failure has to be shown by the table
  const lost = cell()
  void lost.render(true).sendOverride('Set Import', 5)
  lost.render(false)
  await lost.reply(false)
  assert.equal(lost.calls.length, 1)
  assert.match(lost.calls[0], /^Unable to update rate: /)
})

test('a slot in the past cannot be opened for editing', () => {
  const past = cell(true)
  past.render(false).toggleEditor(5)
  assert.deepEqual(past.calls, [])
  const future = cell()
  future.render(false).toggleEditor(5)
  assert.deepEqual(future.calls, ['toggle'])
})

test('closing a box returns focus to the button that opened it, unless focus has moved elsewhere', async () => {
  const input = {}, elsewhere = {}
  const open = focused => {
    const box = cell()
    const editor = box.render(true)
    editor.controlRef.current = { contains: element => element === input, querySelector: () => ({ focus: () => box.calls.push('focus') }) }
    box.document.activeElement = focused ?? box.document.body
    return { ...box, editor }
  }
  const typing = open(input)
  typing.escape()
  assert.deepEqual(typing.calls, ['focus', 'close'])

  const moved = open(elsewhere)
  moved.escape()
  assert.deepEqual(moved.calls, ['close'])

  // In Home Assistant's frame, focus in the page around it also reads as the body here
  const outside = open()
  outside.document.hasFocus = () => false
  outside.escape()
  assert.deepEqual(outside.calls, ['close'])

  // Saving disables the box, which drops focus to the page
  const saved = open()
  void saved.editor.sendOverride('Set Import', 5)
  await saved.reply()
  assert.deepEqual(saved.calls, ['focus', 'close', 'submitted'])
})

test('a failed save returns to the input, which names the error', async () => {
  const box = cell()
  const editor = box.render(true)
  editor.inputRef.current = { focus: () => box.calls.push('input') }
  assert.deepEqual({ ...editor.inputErrorProps }, {})
  void editor.sendOverride('Set Import', 5)
  await box.reply(false)
  const failed = box.render(true)
  assert.match(failed.error, /Unable to update rate/)
  assert.deepEqual({ ...failed.inputErrorProps }, { 'aria-invalid': true, 'aria-describedby': failed.errorId })
  assert.deepEqual(box.calls, ['input'])
})
