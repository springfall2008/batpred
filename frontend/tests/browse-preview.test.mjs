import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/utils/browsePreview.ts', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports })

const { PREVIEW_MAX_BYTES, previewBlockedBySize, previewText } = module.exports

test('large files are not fetched for preview', () => {
  assert.match(previewBlockedBySize(25_000_000), /25\.0 MB, too large to preview/)
  assert.equal(previewBlockedBySize(PREVIEW_MAX_BYTES), null)
  assert.equal(previewBlockedBySize(undefined), null)
})

test('binary content is replaced with a notice', () => {
  assert.match(previewText('SQLite format 3\u0000'), /binary file/)
  assert.equal(previewText('INFO: plan ready'), 'INFO: plan ready')
})
