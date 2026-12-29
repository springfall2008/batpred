import assert from 'node:assert/strict'
import fs from 'node:fs'
import test from 'node:test'
import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

/** The Theme & UI page's plan options, on a phone or a wider screen, with some choices already saved. */
function mount(phone, stored = {}) {
  const hooks = fakeHooks()
  const { PlanOptions } = loadTs(new URL('../src/components/DisplayOptions.tsx', import.meta.url), {
    mocks: { react: hooks.react },
    localStorage: { getItem: key => stored[key] ?? null, setItem: (key, value) => { stored[key] = value } },
    window: { matchMedia: query => ({ matches: phone && query === '(max-width: 700px)' }) },
  })
  const buttons = label => {
    hooks.begin()
    const choice = nodes(PlanOptions()).find(node => node.props?.label === label)
    hooks.flush()
    return nodes(choice.type(choice.props)).filter(node => node.type === 'button')
  }
  return {
    stored,
    selected: (label = 'Layout on phones and tablets') => buttons(label).filter(button => button.props['aria-pressed']).map(text),
    choose: (name, label = 'Layout on phones and tablets') => buttons(label).find(button => text(button) === name).props.onClick(),
  }
}

test('the plan layout, row height and table width are saved only when chosen (#7044, #7079)', () => {
  const phone = mount(true)
  assert.deepEqual(phone.selected(), ['Fit to width'])
  assert.deepEqual(phone.selected('Row height'), ['Comfortable'])
  assert.deepEqual(phone.stored, {}, 'opening the page does not save the defaults')
  phone.choose('Scroll')
  phone.choose('Compact', 'Row height')
  assert.deepEqual(phone.selected('Table width on desktop'), ['Fit content'])
  phone.choose('Fit page', 'Table width on desktop')
  assert.deepEqual(phone.selected('Table width on desktop'), ['Fit page'])
  assert.deepEqual(phone.selected(), ['Scroll'])
  assert.deepEqual(phone.selected('Row height'), ['Compact'])
  assert.deepEqual(phone.stored, { 'predbat-plan-small-screen-layout': 'scroll', 'predbat-plan-row-height': 'compact', 'predbat-plan-table-width': 'page' })
})

test('the plan colours show Cells until Dots is chosen, and are saved only when chosen (#7047)', () => {
  const options = mount(false)
  assert.deepEqual(options.selected('Plan colours'), ['Cells'])
  assert.deepEqual(options.stored, {}, 'opening the page does not save the default')
  options.choose('Dots', 'Plan colours')
  assert.deepEqual(options.selected('Plan colours'), ['Dots'])
  assert.deepEqual(options.stored, { 'predbat-plan-colours': 'dots' })
  assert.deepEqual(mount(false, options.stored).selected('Plan colours'), ['Dots'])
})

test("the plan table's cog links to the Plan options", () => {
  const read = name => fs.readFileSync(new URL(`../src/components/${name}.tsx`, import.meta.url), 'utf8')
  assert.match(read('PlanTable'), /href="\.\/theme#plan-options" aria-label="Plan display options"/)
  assert.match(read('DisplayOptions'), /<section id="plan-options"/)
})
