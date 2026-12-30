import { useEffect, useState } from 'react'

/** Update charts when the document theme changes. */
export function useThemeRevision() {
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const observer = new MutationObserver(() => setRevision((value) => value + 1))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    return () => observer.disconnect()
  }, [])
  return revision
}
