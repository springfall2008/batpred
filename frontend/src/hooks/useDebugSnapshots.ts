import { useEffect, useState } from 'react'

import type { DebugSnapshot } from '../types/plan'

/** The retained debug history snapshots, read again each time a view that links to them opens. They are hours apart, so there is no polling. */
export function useDebugSnapshots(enabled: boolean): DebugSnapshot[] {
  const [snapshots, setSnapshots] = useState<DebugSnapshot[]>([])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    fetch('../debug_history_list', { cache: 'no-store', signal: controller.signal })
      .then((response) => response.ok ? response.json() : [])
      .then((list: unknown) => { if (!controller.signal.aborted) setSnapshots(Array.isArray(list) ? list : []) })
      // The links are an extra on the History view, which works without them
      .catch(() => {})
    return () => controller.abort()
  }, [enabled])
  return snapshots
}
