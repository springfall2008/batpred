import { createContext, domToBlob } from 'modern-screenshot'

/** iOS leaves a canvas with more pixels than this blank. */
const MAX_PIXELS = 4096 * 4096

/** Wide enough to read easily, without making the file larger than it needs to be. A wider table keeps its own size. */
const IMAGE_WIDTH = 1500

/** Draw the first slots of a plan's table as a PNG, including the parts outside the screen or its scroll box. */
export async function planImage(card: HTMLElement, slots: number): Promise<Blob> {
  const scroll = card.querySelector<HTMLElement>('.plan-table-scroll')!
  const table = scroll.querySelector('.plan-table')!
  const rows = table.querySelectorAll('.plan-row')
  // Only when leaving some out. The totals go too, as they are for the whole plan.
  const last = slots < rows.length ? rows[slots - 1] : null
  const units = card.querySelector<HTMLElement>('.plan-units')
  const width = scroll.scrollWidth
  // The box has space around small screens' cards
  const space = 2 * parseFloat(getComputedStyle(scroll).paddingTop)
  const height = Math.ceil((last ?? table).getBoundingClientRect().bottom - table.getBoundingClientRect().top + space) + (units?.offsetHeight ?? 0)
  const context = await createContext(card, {
    // Otherwise the library leaves its hidden iframe on the page
    autoDestruct: true,
    width,
    height,
    scale: Math.min(3, Math.max(1, IMAGE_WIDTH / width), Math.sqrt(MAX_PIXELS / (width * height))),
    backgroundColor: getComputedStyle(card).backgroundColor,
    style: { margin: '0', border: '0', borderRadius: '0', boxShadow: 'none' },
    // These don't change a still picture, and leaving them out takes less than half the time
    includeStyleProperties: [...getComputedStyle(card)].filter((name) => !/^(--|animation|transition|scroll)/.test(name)),
    // Leave out the hidden tips in the cells, any open menu, the later slots and the rest of the card
    filter: (node) => {
      if (!(node instanceof Element)) return true
      if (node.parentElement === card) return node === scroll || node === units
      if (last && node.matches('tr, tfoot') && last.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) return false
      return !node.matches('.popup, .plan-action-menu, .plan-cell-popover')
    },
    onCloneNode: (clone) => {
      const copy = clone as HTMLElement
      Object.assign(copy.querySelector<HTMLElement>('.plan-table-scroll')!.style, { width: '100%', height: 'auto', maxHeight: 'none', overflow: 'visible' })
      // The copied height would stretch the slots that are left
      for (const part of copy.querySelectorAll<HTMLElement>('.plan-table, tbody')) part.style.height = 'auto'
      // Sticky headings, or the day on small screens' cards, would cover the first rows
      for (const heading of copy.querySelectorAll<HTMLElement>('thead th, .plan-day-row')) heading.style.position = 'static'
      // On phones the first heading names the day scrolled to
      const day = copy.querySelector<HTMLElement>('.plan-day-in-view')
      if (day) day.textContent = day.dataset.first ?? ''
    },
  })
  // In Safari and Firefox the library draws the picture again for every striped cell, which takes minutes. The repeats are
  // only for images and fonts that load late, so two are enough.
  context.onCreateForeignObjectSvg = (svg) => {
    context.drawImageCount = Math.min(context.drawImageCount, 2)
    // The library runs a card label's text and its spoken name together, as 'Import p / Import'
    const style = svg.querySelector('style')!
    style.textContent = style.textContent!.replace(/(content: '[^']*?) \/ [^']*'/g, "$1'")
  }
  const blob = await domToBlob(context)
  if (!blob) throw new Error('The browser returned no image')
  return blob
}
