import assert from 'node:assert/strict'
import fs from 'node:fs'
import { test } from 'node:test'

const css = name => fs.readFileSync(new URL(`../src/${name}`, import.meta.url), 'utf8')
const pages = fs.readdirSync(new URL('../src/pages/', import.meta.url)).filter(name => name.endsWith('.css'))

test('full-height pages size against the space under the navigation, not the whole viewport (#6888)', () => {
  for (const page of pages) {
    const source = css(`pages/${page}`)
    assert.doesNotMatch(source, /\bheight:\s*(?:100dvh|calc\(100dvh - (?:56px|var\(--mobile-app-header-height))/, `${page} should use var(--page-height)`)
  }
  for (const page of ['Annual', 'Apps', 'AppsEditor', 'Browse', 'Charts', 'Chat', 'Docs', 'Log', 'Overview']) {
    assert.match(css(`pages/${page}Page.css`), /height: var\(--page-height\)/, `${page}Page.css`)
  }
})

test('the page height follows each navigation layout', () => {
  const app = css('App.css')
  assert.match(app, /\.app-shell \{\n {2}\/\*[^\n]*\*\/\n {2}--page-height: 100dvh;/)
  assert.match(app, /\.app-shell\.navigation-horizontal \{\n {4}--page-height: calc\(100dvh - 56px\);/)
  assert.match(app, /\.app-shell \{\n {4}--page-height: calc\(100dvh - var\(--mobile-app-header-height, 52px\)\);/)
  // A page's top margin must not collapse out of the content area and lengthen short pages.
  assert.match(app, /\.app-content \{\n(?: {2}[^\n]*\n)*? {2}display: flow-root;/)
  // The mobile bar must be exactly the height pages subtract, whatever its border, padding or text size.
  const navigation = css('components/AppNavigation.css')
  assert.match(navigation, /\.mobile-app-header \{[^}]*\n {4}height: var\(--mobile-app-header-height\);/)
  // The bar's height is declared for both mobile breakpoints, which pages and the bar itself depend on.
  assert.match(navigation, /:root \{\n {4}--mobile-app-header-height: 52px;/)
  assert.match(navigation, /:root \{\n {6}--mobile-app-header-height: 44px;/)
})

test('the Overview house, built-in or custom, leaves room for the navigation, title and padding', () => {
  assert.match(css('pages/OverviewPage.css'), /\.overview-scene \{[^}]*width: min\(100%, calc\(\(var\(--page-height\) - 7rem\) \* 1\.25\)\);/)
  assert.ok(css('pages/OverviewPage.tsx').includes('calc((var(--page-height) - 7rem) * ${imageRatio})'), 'custom image')
})
