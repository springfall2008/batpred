import { useEffect, useRef } from 'react'

import './AnnualPage.css'
import embeddedStyles from './AnnualEmbedded.css?inline'

/** Host Predbat's complete What If tool inside the modern dashboard shell. */
export default function AnnualPage() {
  const frameRef = useRef<HTMLIFrameElement>(null)

  function styleEmbeddedPage() {
    const document = frameRef.current?.contentDocument
    if (!document) return

    document.querySelector('.menu-bar')?.remove()
    document.documentElement.classList.toggle('dark-mode', window.document.documentElement.dataset.theme === 'dark')
    document.body.classList.toggle('dark-mode', window.document.documentElement.dataset.theme === 'dark')

    const theme = getComputedStyle(window.document.documentElement)
    for (const name of ['--color-bg', '--color-surface', '--color-text', '--color-text-muted', '--color-border', '--color-charge', '--color-danger', '--focus-ring']) {
      document.documentElement.style.setProperty(name, theme.getPropertyValue(name))
    }

    if (!document.getElementById('modern-annual-frame-style')) {
      const style = document.createElement('style')
      style.id = 'modern-annual-frame-style'
      style.textContent = embeddedStyles
      document.head.append(style)
    }
  }

  useEffect(() => {
    const observer = new MutationObserver(styleEmbeddedPage)
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-preset', 'style'] })
    return () => observer.disconnect()
  }, [])

  return (
    <section className="annual-page">
      <header className="annual-page-header">
        <h1>What If</h1>
        <p>Model the annual cost, savings and payback for different solar, battery and tariff choices.</p>
      </header>
      <iframe ref={frameRef} className="annual-frame" src="../annual" title="Predbat What If" onLoad={styleEmbeddedPage} />
    </section>
  )
}
