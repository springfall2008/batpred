import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, settle, text } from './load-ts.mjs'

/** The dialog, opened, with a stand-in for the browser and for the picture. */
const plan = (hours, start = Date.UTC(2026, 11, 31)) => Array.from({ length: hours * 2 }, (_, index) => new Date(start + index * 1_800_000).toISOString())

async function open({ clipboard, planImage = async () => 'png', times = plan(48) } = {}) {
  const hooks = fakeHooks()
  const links = [], revoked = []
  class ClipboardItem { constructor(data) { this.data = data } }
  const { default: PlanImageDialog } = loadTs(new URL('../src/components/PlanImageDialog.tsx', import.meta.url), {
    mocks: { react: hooks.react, '/planImage': { planImage } },
    navigator: { clipboard }, ClipboardItem, setTimeout: run => run(), clearTimeout() {}, Error, Date,
    URL: { createObjectURL: blob => `blob:${blob}`, revokeObjectURL: url => revoked.push(url) },
    document: { createElement: () => { const link = { click() { links.push([link.href, link.download]) } }; return link } }
  })
  const render = () => {
    hooks.begin()
    const tree = PlanImageDialog({ getCard: () => ({}), times, fileName: 'plan.png', onClose() {} })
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

test('the image holds 24 hours unless another choice is made, and only useful choices are offered', async () => {
  const slots = []
  const dialog = await open({ planImage: async (_, count) => { slots.push(count); return 'png' } })
  const choice = () => nodes(dialog.render()).find(node => node.type?.name === 'Choice')
  assert.equal(choice().props.value, '24')
  assert.deepEqual([...choice().props.options].map(([hours]) => hours), ['12', '24', '48'])
  choice().props.onChange('12')
  assert.match(text(dialog.render()), /Creating image…/, 'the old picture goes while the new one is made')
  for (let count = 0; count < 3; count++) await settle()
  assert.deepEqual(slots, [48, 24])
  assert.equal(nodes(dialog.render()).find(node => node.type === 'img').props.src, 'blob:png')
  assert.deepEqual(dialog.revoked, ['blob:png'])

  const offered = async hours => [...nodes((await open({ times: plan(hours) })).render()).find(node => node.type?.name === 'Choice')?.props.options ?? []].map(([length]) => length)
  assert.deepEqual(await offered(30), ['12', '24', '48'])
  assert.deepEqual(await offered(24), ['12', '24'])
  assert.deepEqual(await offered(10), [])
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

test('the picture covers the slots asked for, leaves out tips and other parts of the card, and stays within the iOS canvas limit', async () => {
  class Element {
    style = {}
    constructor(props = {}) { Object.assign(this, props) }
    matches(selector) { return selector.split(', ').includes(this.selector) }
  }
  // Ten slots of 900 px below the top of the table, in document order
  const rows = Array.from({ length: 10 }, (_, index) => new Element({
    selector: 'tr', index, getBoundingClientRect: () => ({ bottom: 100 + (index + 1) * 900 }),
    compareDocumentPosition: other => other.index > index ? 4 : other.index < index ? 2 : 0
  }))
  const table = { querySelectorAll: () => rows, getBoundingClientRect: () => ({ top: 100, bottom: 9100 }) }
  const scroll = new Element({ scrollWidth: 1400, querySelector: () => table })
  const units = new Element({ offsetHeight: 40 })
  const card = new Element({ querySelector: selector => selector === '.plan-units' ? units : scroll })
  scroll.parentElement = units.parentElement = card
  let options
  const style = { textContent: "content: 'Import p / Import';\n  content: '';\n  content: 'Load / Load';" }
  const { planImage } = loadTs(new URL('../src/utils/planImage.ts', import.meta.url), {
    mocks: { 'modern-screenshot': {
      createContext: async (_, given) => options = { ...given, drawImageCount: 0 },
      // Safari counts a redraw for every striped cell
      domToBlob: async context => { context.drawImageCount = 400; context.onCreateForeignObjectSvg({ querySelector: () => style }); return 'png' }
    } },
    Element, Error, Node: { DOCUMENT_POSITION_FOLLOWING: 4 }, getComputedStyle: () => Object.assign(['color', '--color-text', 'transition-delay', 'width'], { backgroundColor: 'white', paddingTop: '6px' })
  })
  assert.equal(await planImage(card, 10), 'png')
  assert.deepEqual([options.width, options.height], [1400, 9052])
  assert.equal(options.drawImageCount, 2)
  assert.equal(style.textContent, "content: 'Import p';\n  content: '';\n  content: 'Load';")
  assert.equal(options.autoDestruct, true)
  assert.ok(options.width * options.height * options.scale ** 2 <= 4096 * 4096 + 1)
  assert.deepEqual([...options.includeStyleProperties], ['color', 'width'])
  assert.equal(options.filter({}), true)
  assert.equal(options.filter(scroll), true)
  assert.equal(options.filter(units), true)
  assert.equal(options.filter(new Element({ parentElement: card })), false)
  assert.equal(options.filter(new Element({ parentElement: scroll })), true)
  assert.equal(options.filter(new Element({ parentElement: scroll, selector: '.popup' })), false)

  const totals = new Element({ selector: 'tfoot', index: 10 })
  assert.equal(options.filter(totals), true)
  await planImage(card, 4)
  assert.equal(options.height, 4 * 900 + 40 + 12)
  assert.deepEqual(rows.map(row => options.filter(row)), rows.map((_, index) => index < 4))
  assert.equal(options.filter(totals), false, 'the totals are for the whole plan')

  scroll.scrollWidth = 2500
  await planImage(card, 4)
  assert.equal(options.scale, 1, 'a wide table is not shrunk')

  const heading = new Element(), box = new Element(), day = new Element({ textContent: 'Thu', dataset: { first: 'Tue' } })
  options.onCloneNode(new Element({ querySelector: selector => selector === '.plan-table-scroll' ? box : day, querySelectorAll: () => [heading] }))
  assert.equal(heading.style.position, 'static')
  assert.equal(box.style.maxHeight, 'none')
  assert.equal(day.textContent, 'Tue')
})
