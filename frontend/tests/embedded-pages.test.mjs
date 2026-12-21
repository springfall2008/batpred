import assert from 'node:assert/strict'
import fs from 'node:fs'
import vm from 'node:vm'
import { test } from 'node:test'

import ts from 'typescript'

const read = (path) => fs.readFileSync(new URL(path, import.meta.url), 'utf8')
const compiled = ts.transpileModule(read('../src/utils/embeddedPage.ts'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
}).outputText
function fakeElement() {
  const classes = new Set()
  const properties = new Map()
  return {
    classes,
    properties,
    classList: { toggle: (name, on) => { if (on) classes.add(name); else classes.delete(name) } },
    style: { setProperty: (name, value) => properties.set(name, value) },
  }
}

function fakeFrameDocument() {
  const appended = []
  let menuBarRemoved = false
  return {
    appended,
    get menuBarRemoved() { return menuBarRemoved },
    documentElement: fakeElement(),
    body: fakeElement(),
    head: { append: (node) => appended.push(node) },
    querySelector: (selector) => selector === '.menu-bar' && !menuBarRemoved ? { remove: () => { menuBarRemoved = true } } : null,
    getElementById: (id) => appended.find((node) => node.id === id) ?? null,
    createElement: (tag) => ({ tag, id: '', textContent: '' }),
  }
}

const host = { documentElement: { dataset: { theme: 'dark' } } }
const module = { exports: {} }
vm.runInNewContext(compiled, {
  module,
  exports: module.exports,
  document: host,
  getComputedStyle: () => ({ getPropertyValue: (name) => `value-of${name}` }),
})
const { APPS_CONTROL_IDS, styleEmbeddedDocument } = module.exports

const webSource = read('../../apps/predbat/web.py')
const helperSource = read('../../apps/predbat/web_helper.py')

test('the classic apps page still renders every control the Apps page drives', () => {
  // A rename in web.py would otherwise leave the modern Save button disabled with no error.
  for (const id of Object.values(APPS_CONTROL_IDS)) {
    assert.match(webSource, new RegExp(`id="${id}"`), `web.py no longer renders id="${id}"`)
  }
})

test('the classic apps rows keep the attributes the Apps page groups by', () => {
  // The Apps page reads these through dataset, so pin the names, not the quoting.
  assert.match(webSource, /data-arg-name\s*=/)
  assert.match(webSource, /data-nested-path\s*=/)
})

test('the classic chat page still renders the links the Chat page opens in the shell', () => {
  // ChatPage selects these exact link targets; a rename would leave them opening inside the frame.
  const chatSource = read('../../apps/predbat/web_chat.py')
  const chatPage = read('../src/pages/ChatPage.tsx')
  for (const href of ['./log', './components']) {
    assert.ok(chatSource.includes(`href="${href}"`), `web_chat.py no longer renders href="${href}"`)
    assert.ok(chatPage.includes(`a[href="${href}"]`), `ChatPage no longer selects a[href="${href}"]`)
  }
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

test('styleEmbeddedDocument hides the menu bar, follows the theme and adds its style once', () => {
  const frame = fakeFrameDocument()
  host.documentElement.dataset.theme = 'dark'
  styleEmbeddedDocument(frame, 'test-style', 'body { margin: 0 }')
  styleEmbeddedDocument(frame, 'test-style', 'body { margin: 0 }')

  assert.equal(frame.menuBarRemoved, true)
  assert.ok(frame.documentElement.classes.has('dark-mode'))
  assert.ok(frame.body.classes.has('dark-mode'))
  assert.equal(frame.documentElement.properties.get('--color-charge'), 'value-of--color-charge')
  assert.equal(frame.appended.length, 1)
  assert.equal(frame.appended[0].textContent, 'body { margin: 0 }')

  host.documentElement.dataset.theme = 'light'
  styleEmbeddedDocument(frame, 'test-style', 'body { margin: 0 }')
  assert.ok(!frame.documentElement.classes.has('dark-mode'))
  assert.ok(!frame.body.classes.has('dark-mode'))
})

test('every embedded page restyles when the theme, preset or custom colours change', () => {
  const hook = read('../src/hooks/useHostThemeChange.ts')
  for (const attribute of ['data-theme', 'data-preset', 'style']) {
    assert.match(hook, new RegExp(`attributeFilter: \\[[^\\]]*'${attribute}'`), `useHostThemeChange should watch ${attribute}`)
  }
  for (const page of ['AppsPage', 'AnnualPage', 'ChatPage']) {
    assert.match(read(`../src/pages/${page}.tsx`), /useHostThemeChange\(/, `${page} should restyle on theme changes`)
  }
})
