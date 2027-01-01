import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

// The classic plan page's override handlers live in web_helper.py; run them against a fake page
const helper = fs.readFileSync(new URL('../../apps/predbat/web_helper.py', import.meta.url), 'utf8')
const source = name => helper.match(new RegExp(` {4}function ${name}\\([\\s\\S]*?\\n {4}\\}\\n`))[0]

function sent(call, box, overridesData = { manual_import_rates: [] }) {
  let body
  vm.runInNewContext(`${['handleRateOverride', 'handleLoadOverride', 'handleSocOverride'].map(source).join('')}\n${call}`, {
    window: { overridesData },
    document: { getElementById: () => ({ value: box }) },
    FormData,
    getMinutesFromTimeString: () => 60,
    closeDropdowns() {},
    fetch(url, options) { body = options.body; return new Promise(() => {}) }
  })
  return body.get('rate')
}

test('a blank box is sent blank for Predbat to refuse, never as 0', () => {
  for (const call of ["handleRateOverride('t', 'import', 'x')", "handleLoadOverride('t', 'x')", "handleSocOverride('t', 'x')", "handleSocOverride('t', 'x', false, true)"]) {
    assert.equal(sent(call, ''), '', call)
    assert.equal(sent(call, '0'), '0', call)
    assert.equal(sent(call, '12.5'), '12.5', call)
  }
})

test('Clear still sends the stored value, including 0', () => {
  assert.equal(sent("handleRateOverride('t', 'import', null, true)", '', { manual_import_rates: [{ minutes: 60, rate: 0 }] }), '0')
  assert.equal(sent("handleRateOverride('t', 'import', null, true)", '', { manual_import_rates: [{ minutes: 60, rate: 7 }] }), '7')
})
