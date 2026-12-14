import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { SCENE_IMAGES } from './houseImages'
import { DEFAULT_HOUSE_POSITIONS, HOUSE_SETTINGS_EVENT, HOUSE_VARIANTS, houseImageUrl, housePointFromPointer, loadHouseSettings, type HousePositions, type HouseSettings } from './houseSettings'
import './HouseEditor.css'

type PointKey = keyof HousePositions
const GROUPS: { name: string; keys: PointKey[] }[] = [
  { name: 'Grid card', keys: ['cardGrid'] }, { name: 'Solar card', keys: ['cardSolar'] },
  { name: 'Home card', keys: ['cardHome'] }, { name: 'Battery card', keys: ['cardBattery'] },
  { name: 'Car card', keys: ['cardCar'] }, { name: 'Heat pump card', keys: ['cardHeatPump'] },
  { name: 'Solar to battery flow', keys: ['solarStart', 'solarBend', 'solarEnd'] },
  { name: 'Battery to home flow', keys: ['homeStart', 'homeBend', 'homeEnd'] },
  { name: 'Battery and grid flow', keys: ['gridStart', 'gridBend', 'gridEnd'] },
  { name: 'Battery to car flow', keys: ['carStart', 'carBend', 'carEnd'] }
]
const describeVariant = (variant: string) => {
  const features = [variant.includes('car') && 'Car', variant.includes('heat-pump') && 'Heat-Pump'].filter(Boolean)
  return `House${features.length ? ` w. ${features.join(' & ')}` : ''}${variant.endsWith('-snow') ? ' (Snow)' : ''}`
}
const clonePositions = (positions: HousePositions) => structuredClone(positions)

export default function HouseEditor() {
  const [settings, setSettings] = useState<HouseSettings | null>(null)
  const [draft, setDraft] = useState<HousePositions>(() => clonePositions(DEFAULT_HOUSE_POSITIONS))
  const [variant, setVariant] = useState<string>('day-house')
  const [groupIndex, setGroupIndex] = useState(0)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [imageVersion, setImageVersion] = useState(0)
  const svgRef = useRef<SVGSVGElement>(null)
  const dragging = useRef<PointKey | null>(null)
  const savedPositions = settings?.positions ?? DEFAULT_HOUSE_POSITIONS
  const dirty = JSON.stringify(draft) !== JSON.stringify(savedPositions)

  const refresh = async (replaceDraft = false) => {
    const next = await loadHouseSettings()
    setSettings(next)
    if (replaceDraft) setDraft(clonePositions(next.positions ?? DEFAULT_HOUSE_POSITIONS))
  }
  useEffect(() => { void refresh(true).catch(() => setError('Unable to load custom house settings.')) }, [])
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) event.preventDefault() }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])

  const request = async (url: string, options: RequestInit, replaceDraft = false) => {
    setBusy(true); setError('')
    try {
      const response = await fetch(url, options)
      if (!response.ok) {
        const message = await response.text()
        throw new Error(message || `HTTP ${response.status}`)
      }
      await refresh(replaceDraft)
      setImageVersion(Date.now())
      window.dispatchEvent(new Event(HOUSE_SETTINGS_EVENT))
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update custom house settings.')
    } finally { setBusy(false) }
  }
  const upload = (file: File | undefined) => {
    if (!file) return
    if (!['image/png', 'image/webp'].includes(file.type)) { setError('Choose a PNG or WebP image.'); return }
    if (file.size > 10 * 1024 * 1024) { setError('Images must be no larger than 10 MB.'); return }
    void request(houseImageUrl(variant), { method: 'PUT', headers: { 'Content-Type': file.type }, body: file })
  }
  const setPoint = (key: PointKey, x: number, y: number) => setDraft(current => ({
    ...current, [key]: { x: Math.max(0, Math.min(1500, Math.round(x))), y: Math.max(0, Math.min(1200, Math.round(y))) }
  }))
  const movePoint = (event: PointerEvent<SVGSVGElement>) => {
    if (!dragging.current || !svgRef.current) return
    const bounds = svgRef.current.getBoundingClientRect()
    if (!bounds.width || !bounds.height) return
    const point = housePointFromPointer(event.clientX, event.clientY, bounds)
    setPoint(dragging.current, point.x, point.y)
  }
  const keyboardMove = (event: KeyboardEvent<SVGCircleElement>, key: PointKey) => {
    const delta: Record<string, [number, number]> = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }
    const movement = delta[event.key]
    if (!movement) return
    event.preventDefault()
    const step = event.shiftKey ? 10 : 1
    setPoint(key, draft[key].x + movement[0] * step, draft[key].y + movement[1] * step)
  }
  const custom = settings?.images.includes(variant) ?? false
  const preview = custom ? `${houseImageUrl(variant)}?v=${imageVersion}` : SCENE_IMAGES[variant]
  const group = GROUPS[groupIndex]

  return <section id="house-images" className="theme-section house-editor"><h2>Custom house images</h2>
    <p>Upload PNG or WebP images (up to 10 MB each). A 5:4 aspect ratio is recommended. All custom images share these line positions, so keep the features in the same relative places.</p>
    {error && <p role="alert" className="theme-message">{error}</p>}
    {!settings ? <button type="button" onClick={() => void refresh(true).catch(() => setError('Unable to load custom house settings.'))}>Retry loading images</button> : <>
      <div className="house-editor-controls"><label>Image variation <select value={variant} onChange={event => setVariant(event.target.value)}>{(['day', 'night'] as const).map(time => <optgroup key={time} label={time === 'day' ? 'Day' : 'Night'}>{HOUSE_VARIANTS.filter(name => name.startsWith(`${time}-`)).map(name => <option value={name} key={name}>{describeVariant(name)}{settings.images.includes(name) ? ' (custom)' : ''}</option>)}</optgroup>)}</select></label>
        <label className="house-upload">Upload image <input type="file" accept="image/png,image/webp" disabled={busy} onChange={event => { upload(event.target.files?.[0]); event.target.value = '' }} /></label>
        <button type="button" disabled={!custom || busy} onClick={() => void request(houseImageUrl(variant), { method: 'DELETE' })}>Remove image</button>
      </div>
      <label>Line to adjust <select value={groupIndex} onChange={event => setGroupIndex(Number(event.target.value))}>{GROUPS.map((item, index) => <option value={index} key={item.name}>{item.name}</option>)}</select></label>
      <p>Drag the highlighted points. You can also focus a point and use the arrow keys; hold Shift to move further.</p>
      <div className="house-preview"><img src={preview} alt="House image preview" /><svg ref={svgRef} viewBox="0 0 1500 1200" preserveAspectRatio="none" aria-label="Line position editor" onPointerMove={movePoint} onPointerUp={() => { dragging.current = null }} onPointerCancel={() => { dragging.current = null }}>
        {group.keys.length > 1 && <polyline points={group.keys.map(key => `${draft[key].x},${draft[key].y}`).join(' ')} />}
        {group.keys.map((key, index) => <g key={key}>
          <circle cx={draft[key].x} cy={draft[key].y} r="18" tabIndex={0} role="button" aria-label={`${group.name} ${group.keys.length === 1 ? 'endpoint' : ['start', 'bend', 'end'][index]}, position ${draft[key].x}, ${draft[key].y}`} onKeyDown={event => keyboardMove(event, key)} onPointerDown={event => { dragging.current = key; event.currentTarget.setPointerCapture(event.pointerId); event.preventDefault() }} />
          <text x={draft[key].x} y={draft[key].y - 28} textAnchor="middle" aria-hidden="true">{group.keys.length === 1 ? 'Endpoint' : ['Start', 'Bend', 'End'][index]}</text>
        </g>)}
      </svg></div>
      <p className="house-preview-caption">{variant.startsWith('day-') ? 'Day' : 'Night'} — {describeVariant(variant)} ({custom ? 'Custom' : 'Default'}){!custom && settings.images.length > 0 && ' — uses the original line positions while any custom image is uploaded'}</p>
      <div className="house-editor-controls"><span role="status">{dirty ? 'Unsaved position changes' : 'Positions saved'}</span>
        <button type="button" disabled={!dirty || busy} onClick={() => setDraft(clonePositions(savedPositions))}>Cancel</button>
        <button type="button" disabled={!dirty || busy} onClick={() => void request('../api/house/positions', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ positions: draft }) }, true)}>Save positions</button>
        <button type="button" disabled={busy} onClick={() => void request('../api/house/positions', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ positions: null }) }, true)}>Reset positions</button>
        <button type="button" disabled={busy} onClick={() => { if (window.confirm('Remove all custom house images and reset their line positions?')) void request('../api/house', { method: 'DELETE' }, true) }}>Reset all customisations</button>
      </div>
    </>}
  </section>
}
