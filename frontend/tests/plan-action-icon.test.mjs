import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import vm from 'node:vm'
import { renderToStaticMarkup } from 'react-dom/server'
import ts from 'typescript'

const source = fs.readFileSync(new URL('../src/components/planActionIcon.tsx', import.meta.url), 'utf8')
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports, require: createRequire(import.meta.url) })

test('plan action icons preserve the icon for every action', () => {
  const cases = {
    charge: 'bolt', 'hold-charge': 'bolt', 'freeze-charge': 'snowflake',
    'hold-export': 'pause', 'freeze-export': 'snowflake', 'hold-car': 'car',
    'hold-car-export': 'car', 'hold-iboost': 'water', 'no-charge': 'ban',
    demand: 'house', unknown: 'arrow-right'
  }
  for (const [action, icon] of Object.entries(cases)) {
    assert.match(renderToStaticMarkup(module.exports.getActionIcon(action)), new RegExp(`data-icon="${icon}"`))
  }
  const exporting = renderToStaticMarkup(module.exports.getActionIcon('export'))
  assert.match(exporting, /data-icon="bolt"/)
  assert.match(exporting, /data-icon="arrow-trend-up"/)
})
