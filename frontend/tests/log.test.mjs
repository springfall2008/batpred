import assert from 'node:assert/strict'
import fs from 'node:fs'

import { runTs } from './load-ts.mjs'

const page = fs.readFileSync(new URL('../src/pages/LogPage.tsx', import.meta.url), 'utf8')
assert.match(page, /href="\.\.\/debug_log">[^<]*<FontAwesomeIcon [^>]+>\s*Download log/)
assert.match(page, /href="\.\.\/debug_yaml">[^<]*<FontAwesomeIcon [^>]+>\s*Download debug YAML/)
assert.match(page, /href="\.\.\/debug_history_download_recent">[^<]*<FontAwesomeIcon [^>]+>\s*Download debug history/)
assert.doesNotMatch(page, /debug_enable/)

const source = fs.readFileSync(new URL('../src/utils/log.ts', import.meta.url), 'utf8')
const loaded = runTs(source)

const line = (line_number, raw_message) => ({ line_number, raw_message })
const merged = loaded.mergeLogLines([line(2, 'old'), line(3, 'three')], [line(1, 'one'), line(2, 'new')], 3)

assert.equal(merged.map((item) => item.line_number).join(','), '3,2,1')
assert.equal(merged[1].raw_message, 'new')

const limited = loaded.mergeLogLines(
  [line(1, 'one'), line(2, 'two')],
  [line(3, 'three'), line(4, 'four')],
  3
)

assert.equal(limited.map((item) => item.line_number).join(','), '4,3,2')
