import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

import ts from 'typescript'

const read = (path) => fs.readFileSync(new URL(path, import.meta.url), 'utf8')
const compiled = ts.transpileModule(read('../src/utils/embeddedPage.ts'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText
const module = { exports: {} }
vm.runInNewContext(compiled, { module, exports: module.exports })
const { APPS_CONTROL_IDS } = module.exports

const webSource = read('../../apps/predbat/web.py')
const helperSource = read('../../apps/predbat/web_helper.py')

test('the classic apps page still renders every control the Apps page drives', () => {
  // A rename in web.py would otherwise leave the modern Save button disabled with no error.
  for (const id of Object.values(APPS_CONTROL_IDS)) {
    assert.match(webSource, new RegExp(`id="${id}"`), `web.py no longer renders id="${id}"`)
  }
})

test('the classic apps rows keep the attributes the Apps page groups by', () => {
  assert.match(webSource, /data-arg-name="/)
  assert.match(webSource, /data-nested-path='/)
})

test('the classic menu bar the embedded pages hide still uses its class name', () => {
  assert.match(helperSource, /class="menu-bar"/)
})

test('the embedded pages share one styling helper', () => {
  for (const page of ['AppsPage', 'AnnualPage', 'ChatPage']) {
    const source = read(`../src/pages/${page}.tsx`)
    assert.match(source, /styleEmbeddedDocument\(/, `${page} should use styleEmbeddedDocument`)
    assert.doesNotMatch(source, /querySelector\('\.menu-bar'\)/, `${page} should not hide the menu bar itself`)
  }
})
