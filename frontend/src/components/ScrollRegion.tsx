import { useEffect, useRef, useState, type ReactNode } from 'react'

/** A named box that scrolls sideways, which the keyboard can reach only while there is something to scroll. */
export default function ScrollRegion({ label, className, children }: { label: string; className: string; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  const [scrolls, setScrolls] = useState(false)

  useEffect(() => {
    const box = ref.current
    if (!box) return
    const observer = new ResizeObserver(() => setScrolls(box.scrollWidth > box.clientWidth))
    observer.observe(box)
    if (box.firstElementChild) observer.observe(box.firstElementChild)
    return () => observer.disconnect()
  }, [])

  return <div className={className} ref={ref} role="region" aria-label={label} tabIndex={scrolls ? 0 : undefined}>{children}</div>
}
