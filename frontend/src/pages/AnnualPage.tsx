import { useRef } from 'react'

import { useHostThemeChange } from '../hooks/useHostThemeChange'
import { styleEmbeddedDocument } from '../utils/embeddedPage'

import './AnnualPage.css'
import embeddedStyles from './AnnualEmbedded.css?inline'

/** Host Predbat's complete What If tool inside the modern dashboard shell. */
export default function AnnualPage() {
  const frameRef = useRef<HTMLIFrameElement>(null)

  function styleEmbeddedPage() {
    const frameDocument = frameRef.current?.contentDocument
    if (frameDocument) styleEmbeddedDocument(frameDocument, 'modern-annual-frame-style', embeddedStyles)
  }

  useHostThemeChange(styleEmbeddedPage)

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
