import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import ts from 'typescript'

const require = createRequire(import.meta.url)
const source = fs.readFileSync(new URL('../src/pages/KrakenKeyPage.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS } }).outputText

test('existing keys require confirmation before generating a replacement', async () => {
  const state = []
  let index = 0
  const calls = []
  const module = { exports: {} }
  vm.runInNewContext(compiled, {
    module, exports: module.exports,
    require(name) {
      if (name === 'react') return { useState(initial) { const slot = index++; if (!(slot in state)) state[slot] = initial; return [state[slot], value => { state[slot] = value }] } }
      if (name.endsWith('.css')) return {}
      return require(name)
    },
    fetch: async (_url, options) => { calls.push(JSON.parse(options.body)); return { ok: true, json: async () => ({ status: 'existing', masked: '***' }) } },
  })
  function render() { index = 0; return module.exports.default() }
  function elements(node) {
    if (!node || typeof node !== 'object') return []
    return [node, ...[node.props?.children].flat(Infinity).flatMap(elements)]
  }
  let page = elements(render())
  page.find(node => node.type === 'textarea').props.onChange({ target: { value: 'test-token' } })
  page = elements(render())
  await page.find(node => node.type === 'button' && node.props.children === 'Check account').props.onClick()
  page = elements(render())
  let generate = page.find(node => node.type === 'button' && node.props.children === 'Generate new key')
  assert.equal(generate.props.disabled, true)
  assert.equal(calls.length, 1)
  page.find(node => node.type === 'input' && node.props.type === 'checkbox').props.onChange({ target: { checked: true } })
  page = elements(render())
  generate = page.find(node => node.type === 'button' && node.props.children === 'Generate new key')
  assert.equal(generate.props.disabled, false)
  await generate.props.onClick()
  assert.equal(calls[1].action, 'generate')
})
