import { useEffect, useRef } from 'react'

/** Call onChange whenever the shell's theme, preset or custom colours change. */
export function useHostThemeChange(onChange: () => void) {
  const callback = useRef(onChange)
  useEffect(() => { callback.current = onChange })
  useEffect(() => {
    const observer = new MutationObserver(() => callback.current())
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'data-preset', 'style'] })
    return () => observer.disconnect()
  }, [])
}
