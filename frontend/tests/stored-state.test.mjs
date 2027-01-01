import assert from 'node:assert/strict'
import fs from 'node:fs'

import { runTs } from './load-ts.mjs'

const source = fs.readFileSync(new URL('../src/hooks/useStoredState.ts', import.meta.url), 'utf8')

const { resolveStoredValue } = runTs(source, {
  require(name) {
    assert.equal(name, 'react')
    return { useEffect() {}, useState() {} }
  }
})

assert.equal(resolveStoredValue('48', 24, [12, 24, 48]), 48)
assert.equal(resolveStoredValue('unknown', 'battery', ['battery', 'solar']), 'battery')

console.log('stored state tests passed')
