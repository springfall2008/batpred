import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

import { fakeHooks, runTs, settle } from './load-ts.mjs'

const table = fs.readFileSync(new URL('../src/components/PlanTable.tsx', import.meta.url), 'utf8')
const source = table.match(/function useCellEditor[\s\S]*?\n\}\n/)[0]

function cell(isPast = false) {
  const hooks = fakeHooks()
  const calls = []
  let reply
  const { useCellEditor } = runTs(`${source}\nexport { useCellEditor }`, {
    ...hooks.react, Error, String,
    flushSync: callback => callback(),
    document: { addEventListener() {}, removeEventListener() {} },
    buildOverrideForm: () => new FormData(),
    fetch: () => new Promise(resolve => { reply = () => resolve({ ok: true, json: async () => ({ success: true }) }) })
  })
  return {
    calls,
    render(open) {
      hooks.begin()
      const editor = useCellEditor({ row: { time: '' }, isPast, open, onToggle: () => calls.push('toggle'), onClose: () => calls.push('close'), onOverrideSubmitted: () => calls.push('submitted'), subject: 'rate' })
      hooks.flush()
      return editor
    },
    async reply() { reply(); await settle() }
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
})

test('a slot in the past cannot be opened for editing', () => {
  const past = cell(true)
  past.render(false).toggleEditor(5)
  assert.deepEqual(past.calls, [])
  const future = cell()
  future.render(false).toggleEditor(5)
  assert.deepEqual(future.calls, ['toggle'])
})
