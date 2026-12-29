import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

/** The dialog, opened, with a stand-in for the browser and for the picture. */
async function open({ clipboard, planImage = async () => 'png' } = {}) {
  const hooks = fakeHooks()
  const links = [], revoked = []
  class ClipboardItem { constructor(data) { this.data = data } }
  const { default: PlanImageDialog } = loadTs(new URL('../src/components/PlanImageDialog.tsx', import.meta.url), {
    mocks: { react: hooks.react, '/planImage': { planImage } },
    navigator: { clipboard }, ClipboardItem, setTimeout: run => run(), clearTimeout() {}, Error,
    URL: { createObjectURL: blob => `blob:${blob}`, revokeObjectURL: url => revoked.push(url) },
    document: { createElement: () => { const link = { click() { links.push([link.href, link.download]) } }; return link } }
  })
  const render = () => {
    hooks.begin()
    const tree = PlanImageDialog({ getCard: () => ({}), fileName: 'plan.png', onClose() {} })
    hooks.flush()
    return tree
  }
  const first = render()
  for (let count = 0; count < 3; count++) await settle()
  const button = name => nodes(render().props.footer).find(node => node.type === 'button' && text(node) === name)
  return { first, render, button, links, revoked, unmount: hooks.unmount }
}

test('the dialog says it is working, then shows the picture and saves it', async () => {
  const dialog = await open()
  assert.match(text(dialog.first), /Creating image…/)
  assert.equal(dialog.first.props.footer, null)
  assert.equal(nodes(dialog.render()).find(node => node.type === 'img').props.src, 'blob:png')
  assert.doesNotMatch(text(dialog.render()), /Creating image/)
  assert.match(text(nodes(dialog.render()).find(node => node.props?.role === 'status')), /Image ready/)
  dialog.button('Save image').props.onClick()
  assert.deepEqual(dialog.links, [['blob:png', 'plan.png']])
  dialog.unmount()
  assert.deepEqual(dialog.revoked, ['blob:png'])
})

test('copying is offered only where the browser has it, as plain http does not', async () => {
  assert.equal((await open()).button('Copy image'), undefined)
  const written = []
  const dialog = await open({ clipboard: { write: async ([item]) => { written.push(item.data['image/png']) } } })
  dialog.button('Copy image').props.onClick()
  await settle()
  assert.deepEqual(written, ['png'])
  assert.ok(dialog.button('Copied'))
})

test('a refused copy and a failed picture each say so', async () => {
  const alert = dialog => { const tree = dialog.render(); return text([...nodes(tree), ...nodes(tree.props.footer)].find(node => node.props?.role === 'alert')) }
  const refused = await open({ clipboard: { write: async () => { throw new Error('denied') } } })
  refused.button('Copy image').props.onClick()
  await settle()
  assert.match(alert(refused), /did not allow copying/)
  assert.match(text(refused.render().props.footer), /did not allow copying/, 'the image may be scrolled, the buttons are always in view')
  assert.ok(refused.button('Save image'))
  const failed = await open({ planImage: async () => { throw new Error('too big') } })
  assert.match(alert(failed), /Unable to create the image: too big/)
  assert.equal(failed.button('Save image'), undefined)
})

test('the picture covers the whole table, leaves out tips and other parts of the card, and stays within the iOS canvas limit', async () => {
  class Element {
    style = {}
    constructor(props = {}) { Object.assign(this, props) }
    matches(selector) { return selector.split(', ').includes(this.selector) }
  }
  const scroll = new Element({ scrollWidth: 1400, querySelector: () => ({ getBoundingClientRect: () => ({ height: 9000 }) }) })
  const units = new Element({ offsetHeight: 40 })
  const card = new Element({ querySelector: selector => selector === '.plan-units' ? units : scroll })
  scroll.parentElement = units.parentElement = card
  let options
  const { planImage } = loadTs(new URL('../src/utils/planImage.ts', import.meta.url), {
    mocks: { 'modern-screenshot': {
      createContext: async (_, given) => options = { ...given, drawImageCount: 0 },
      // Safari counts a redraw for every striped cell
      domToBlob: async context => { context.drawImageCount = 400; context.onCreateForeignObjectSvg(); return 'png' }
    } },
    Element, Error, getComputedStyle: () => Object.assign(['color', '--color-text', 'transition-delay', 'width'], { backgroundColor: 'white' })
  })
  assert.equal(await planImage(card), 'png')
  assert.deepEqual([options.width, options.height], [1400, 9040])
  assert.equal(options.drawImageCount, 2)
  assert.equal(options.autoDestruct, true)
  assert.ok(options.width * options.height * options.scale ** 2 <= 4096 * 4096 + 1)
  assert.deepEqual([...options.includeStyleProperties], ['color', 'width'])
  assert.equal(options.filter({}), true)
  assert.equal(options.filter(scroll), true)
  assert.equal(options.filter(units), true)
  assert.equal(options.filter(new Element({ parentElement: card })), false)
  assert.equal(options.filter(new Element({ parentElement: scroll })), true)
  assert.equal(options.filter(new Element({ parentElement: scroll, selector: '.popup' })), false)

  const heading = new Element(), box = new Element(), day = new Element({ textContent: 'Thu', dataset: { first: 'Tue' } })
  options.onCloneNode(new Element({ querySelector: selector => selector === '.plan-table-scroll' ? box : day, querySelectorAll: () => [heading] }))
  assert.equal(heading.style.position, 'static')
  assert.equal(box.style.maxHeight, 'none')
  assert.equal(day.textContent, 'Tue')
})
