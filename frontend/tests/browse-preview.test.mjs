import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import ts from 'typescript'

const require = createRequire(import.meta.url)
const transpile = (path) => ts.transpileModule(fs.readFileSync(new URL(path, import.meta.url), 'utf8'), {
  compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText

const utils = { exports: {} }
vm.runInNewContext(transpile('../src/utils/browsePreview.ts'), { module: utils, exports: utils.exports, Uint8Array })
const { mergeListing, PREVIEW_MAX_BYTES, previewBlockedByContent, previewBlockedBySize } = utils.exports

test('the preview limit uses the same 1024-based megabytes as the file list', () => {
  assert.equal(PREVIEW_MAX_BYTES, 1024 * 1024)
  assert.match(previewBlockedBySize(30 * 1024 * 1024), /30\.0 MB, too large to preview/)
  assert.equal(previewBlockedBySize(PREVIEW_MAX_BYTES), null)
  assert.equal(previewBlockedBySize(undefined), null)
})

test('a fresh folder listing drops deleted files and what was inside deleted folders', () => {
  const files = (...paths) => paths.map(path => ({ path }))
  const paths = list => Array.from(list, file => file.path)
  const current = files('/old.log', '/dir', '/dir/a', '/gone', '/gone/b', '/dir/sub', '/dir/sub/c')
  assert.deepEqual(paths(mergeListing(current, '', files('/dir', '/new.log'))), ['/dir/a', '/dir/sub', '/dir/sub/c', '/dir', '/new.log'])
  assert.deepEqual(paths(mergeListing(current, '/dir', files('/dir/a'))), ['/old.log', '/dir', '/gone', '/gone/b', '/dir/a'])
  // A link can list a file that lives in another folder; it stays listed once
  assert.deepEqual(paths(mergeListing(files('/dir/a'), '', files('/dir/a'))), ['/dir/a'])
})

test('fetched content is refused when it has grown past the limit or is binary', () => {
  const encode = (text) => new TextEncoder().encode(text)
  assert.match(previewBlockedByContent(encode('x'.repeat(PREVIEW_MAX_BYTES + 1))), /too large to preview/)
  assert.match(previewBlockedByContent(encode('SQLite format 3\u0000')), /binary file/)
  assert.equal(previewBlockedByContent(encode('INFO: plan ready')), null)
  // 600k three-byte characters are 1.8 MB on disk, though only 600k characters long
  assert.match(previewBlockedByContent(encode('€'.repeat(600 * 1024))), /1\.8 MB, too large to preview/)
  // 800 KB of bytes that are not UTF-8 stays under the limit, though decoding would triple it
  assert.equal(previewBlockedByContent(new Uint8Array(800 * 1024).fill(0xff)), null)
})

/** Render the real FilePreview with shimmed hooks and a recording fetch. */
function filePreview(file, respond) {
  const slots = [], effects = [], requests = [], cleanups = []
  let cursor = 0
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = initial
      return [slots[index], (next) => { slots[index] = typeof next === 'function' ? next(slots[index]) : next }]
    },
    useEffect(effect) { const index = cursor++; if (!(index in slots)) { slots[index] = true; effects.push(effect) } },
    useCallback: (callback) => callback,
  }
  const module = { exports: {} }
  vm.runInNewContext(transpile('../src/pages/BrowsePage.tsx'), {
    module, exports: module.exports, AbortController, Uint8Array, TextDecoder,
    fetch: (url, init) => { requests.push({ url, signal: init?.signal }); return Promise.resolve(respond()) },
    require(specifier) {
      if (specifier === 'react') return hooks
      if (specifier.endsWith('.css')) return {}
      if (specifier === '@cubone/react-file-manager') return { FileManager: () => null }
      if (specifier === '../utils/browsePreview') return utils.exports
      return require(specifier)
    }
  })
  const text = (node) => !node || typeof node !== 'object' ? (node == null ? '' : String(node)) : [node.props?.children].flat(Infinity).map(text).join('')
  const render = () => { cursor = 0; const tree = module.exports.FilePreview({ file }); effects.splice(0).forEach((effect) => cleanups.push(effect())); return tree }
  return { requests, render, text, unmount: () => cleanups.forEach((cleanup) => cleanup?.()), settle: () => new Promise((resolve) => setTimeout(resolve, 0)) }
}

const response = (body, headers = {}) => ({
  ok: true,
  headers: { get: (name) => headers[name] ?? null },
  body: { cancel: async () => {} },
  arrayBuffer: async () => new TextEncoder().encode(body).buffer,
})

test('a file listed over the limit is not fetched and offers a download', () => {
  const preview = filePreview({ name: 'predbat.log', path: '/predbat.log', size: 30 * 1024 * 1024 }, () => response(''))
  const tree = preview.render()
  assert.equal(preview.requests.length, 0)
  assert.match(preview.text(tree), /too large to preview/)
  assert.ok(JSON.stringify(tree).includes('download?path=.&file=predbat.log'))
})

test('a file that grew past the limit since the listing is refused from the response size', async () => {
  const preview = filePreview({ name: 'predbat.log', path: '/predbat.log', size: 400 * 1024 }, () => response('', { 'content-length': String(30 * 1024 * 1024) }))
  preview.render()
  await preview.settle()
  assert.equal(preview.requests.length, 1)
  assert.match(preview.text(preview.render()), /30\.0 MB, too large to preview/)
})

test('binary content renders a notice, and text renders as is', async () => {
  const binary = filePreview({ name: 'cache.db', path: '/cache.db', size: 20 }, () => response('SQLite format 3\u0000'))
  binary.render()
  await binary.settle()
  assert.match(binary.text(binary.render()), /binary file/)

  const plain = filePreview({ name: 'apps.yaml', path: '/apps.yaml', size: 8 }, () => response('a: 1\n'))
  plain.render()
  await plain.settle()
  assert.equal(plain.text(plain.render()), 'a: 1\n')
})

test('leaving a file aborts its preview request and ignores the late reply', async () => {
  const preview = filePreview({ name: 'apps.yaml', path: '/apps.yaml', size: 8 }, () => response('a: 1\n'))
  preview.render()
  preview.unmount()
  assert.equal(preview.requests[0].signal.aborted, true)
  await preview.settle()
  assert.match(preview.text(preview.render()), /Loading preview/)
})
