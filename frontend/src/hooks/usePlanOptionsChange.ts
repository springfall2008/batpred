import { useEffect, useState } from 'react'

const CHANGED = 'predbat-plan-options'

/** Tell every plan on the page that a plan option was saved. The browser's own storage event only reaches other tabs. */
export function planOptionsChanged() {
  window.dispatchEvent(new Event(CHANGED))
}

/** Draw the component again when a plan option is saved, as it reads them from storage. */
export function usePlanOptionsChange() {
  const [, redraw] = useState(0)
  useEffect(() => {
    const onChanged = () => redraw((count) => count + 1)
    window.addEventListener(CHANGED, onChanged)
    return () => window.removeEventListener(CHANGED, onChanged)
  }, [])
}
