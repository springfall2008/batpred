import { createContext, domToBlob } from 'modern-screenshot'

/** iOS leaves a canvas with more pixels than this blank. */
const MAX_PIXELS = 4096 * 4096

/** Draw a plan's whole table as a PNG, including the parts outside the screen or its scroll box. */
export async function planImage(card: HTMLElement): Promise<Blob> {
  const scroll = card.querySelector<HTMLElement>('.plan-table-scroll')!
  const units = card.querySelector<HTMLElement>('.plan-units')
  const width = scroll.scrollWidth
  const height = Math.ceil(scroll.querySelector('.plan-table')!.getBoundingClientRect().height) + (units?.offsetHeight ?? 0)
  const context = await createContext(card, {
    // Otherwise the library leaves its hidden iframe on the page
    autoDestruct: true,
    width,
    height,
    scale: Math.min(3, Math.sqrt(MAX_PIXELS / (width * height))),
    backgroundColor: getComputedStyle(card).backgroundColor,
    style: { margin: '0', border: '0', borderRadius: '0', boxShadow: 'none' },
    // These don't change a still picture, and leaving them out takes less than half the time
    includeStyleProperties: [...getComputedStyle(card)].filter((name) => !/^(--|animation|transition|scroll)/.test(name)),
    // Leave out the hidden tips in the cells, any open menu and the rest of the card
    filter: (node) => !(node instanceof Element) || (node.parentElement === card ? node === scroll || node === units : !node.matches('.popup, .plan-action-menu, .plan-cell-popover')),
    onCloneNode: (clone) => {
      const copy = clone as HTMLElement
      Object.assign(copy.querySelector<HTMLElement>('.plan-table-scroll')!.style, { width: '100%', height: 'auto', maxHeight: 'none', overflow: 'visible' })
      // Sticky headings would cover the first rows
      for (const heading of copy.querySelectorAll<HTMLElement>('thead th')) heading.style.position = 'static'
      // On phones the first heading names the day scrolled to
      const day = copy.querySelector<HTMLElement>('.plan-day-in-view')
      if (day) day.textContent = day.dataset.first ?? ''
    },
  })
  // In Safari and Firefox the library draws the picture again for every striped cell, which takes minutes. The repeats are
  // only for images and fonts that load late, so two are enough.
  context.onCreateForeignObjectSvg = () => { context.drawImageCount = Math.min(context.drawImageCount, 2) }
  const blob = await domToBlob(context)
  if (!blob) throw new Error('The browser returned no image')
  return blob
}
