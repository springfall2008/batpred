/*
 * The modern UI hosts some classic Predbat pages (Apps, What If, Chat) in an
 * iframe and restyles them. These helpers hold what all of them share.
 */

/** Element ids on the classic /apps page that the Apps page drives. tests/embedded-pages.test.mjs checks web.py still renders them. */
export const APPS_CONTROL_IDS = {
  controls: 'saveControls',
  count: 'changeCount',
  save: 'saveAllButton',
  discard: 'discardAllButton',
} as const

/** Modern theme variables copied into an embedded page so its colours follow the shell. */
const THEME_VARIABLES = ['--color-bg', '--color-surface', '--color-text', '--color-text-muted', '--color-border', '--color-charge', '--color-semantic-contrast', '--color-danger', '--focus-ring']

/** Hide the classic menu bar, follow the shell's light or dark theme and add the page's own styles once. */
export function styleEmbeddedDocument(frameDocument: Document, styleId: string, css: string) {
  frameDocument.querySelector('.menu-bar')?.remove()
  const host = document.documentElement
  const dark = host.dataset.theme === 'dark'
  frameDocument.documentElement.classList.toggle('dark-mode', dark)
  frameDocument.body.classList.toggle('dark-mode', dark)

  const theme = getComputedStyle(host)
  for (const name of THEME_VARIABLES) frameDocument.documentElement.style.setProperty(name, theme.getPropertyValue(name))

  if (!frameDocument.getElementById(styleId)) {
    const style = frameDocument.createElement('style')
    style.id = styleId
    style.textContent = css
    frameDocument.head.append(style)
  }
}
