import { useRef } from 'react'

import { useHostThemeChange } from '../hooks/useHostThemeChange'
import { styleEmbeddedDocument } from '../utils/embeddedPage'

import './ChatPage.css'

/** Host Predbat's complete streaming Chat client inside the modern dashboard shell. */
export default function ChatPage() {
  const frameRef = useRef<HTMLIFrameElement>(null)

  function styleEmbeddedPage() {
    const frameDocument = frameRef.current?.contentDocument
    if (!frameDocument) return
    // Chat links to pages the modern shell also has; open those in the shell.
    frameDocument.querySelectorAll<HTMLAnchorElement>('a[href="./log"], a[href="./components"]').forEach((link) => {
      const href = link.getAttribute('href')!
      if (!href.startsWith('./ui/')) link.setAttribute('href', href.replace('./', './ui/'))
      link.target = '_parent'
    })
    styleEmbeddedDocument(frameDocument, 'modern-chat-frame-style', 'body { height: 100vh !important; margin: 0 !important; padding-top: 0 !important; border: 0 !important; }')
  }

  useHostThemeChange(styleEmbeddedPage)

  return (
    <section className="chat-page">
      <header className="chat-page-header">
        <h1>Chat</h1>
        <p>Ask Predbat about your system, configuration and plan.</p>
      </header>
      <iframe ref={frameRef} className="chat-frame" src="../chat" title="Predbat Chat" onLoad={styleEmbeddedPage} />
    </section>
  )
}
