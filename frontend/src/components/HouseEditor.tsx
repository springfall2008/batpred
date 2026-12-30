import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import ConfirmDialog from './ConfirmDialog'
import { SCENE_IMAGES } from './houseImages'
import { availableHouseVariants, DEFAULT_HOUSE_POSITIONS, HOUSE_SETTINGS_EVENT, houseImageUrl, housePointFromPointer, loadHouseSettings, type HousePositions, type HouseSettings } from './houseSettings'
import './HouseEditor.css'

type PointKey = keyof HousePositions
const GROUPS: { name: string; keys: PointKey[]; feature?: 'car' | 'heat-pump' }[] = [
  { name: 'Grid card', keys: ['cardGrid'] }, { name: 'Solar card', keys: ['cardSolar'] },
  { name: 'Home card', keys: ['cardHome'] }, { name: 'Battery card', keys: ['cardBattery'] },
  { name: 'Car card', keys: ['cardCar'], feature: 'car' }, { name: 'Heat pump card', keys: ['cardHeatPump'], feature: 'heat-pump' },
  { name: 'Solar to battery flow', keys: ['solarStart', 'solarBend', 'solarEnd'] },
  { name: 'Battery to home flow', keys: ['homeStart', 'homeBend', 'homeEnd'] },
  { name: 'Battery and grid flow', keys: ['gridStart', 'gridBend', 'gridEnd'] },
  { name: 'Battery to car flow', keys: ['carStart', 'carBend', 'carEnd'], feature: 'car' }
]
const describeVariant = (variant: string) => {
  const features = [variant.includes('car') && 'car', variant.includes('heat-pump') && 'heat pump'].filter(Boolean)
  return `${variant.startsWith('day-') ? 'Day' : 'Night'}: house${features.length ? ` with ${features.join(' and ')}` : ''}${variant.endsWith('-snow') ? ', snow' : ''}`
}
const clonePositions = (positions: HousePositions) => structuredClone(positions)

export default function HouseEditor({ hasCar, hasHeatPump }: { hasCar?: boolean; hasHeatPump?: boolean }) {
  const [settings, setSettings] = useState<HouseSettings | null>(null)
  const [draft, setDraft] = useState<HousePositions>(() => clonePositions(DEFAULT_HOUSE_POSITIONS))
  const [chosenVariant, setVariant] = useState<string>('day-house')
  const [groupName, setGroupName] = useState(GROUPS[0].name)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmingReset, setConfirmingReset] = useState(false)
  const [imageVersion, setImageVersion] = useState(0)
  const svgRef = useRef<SVGSVGElement>(null)
  const variantRef = useRef<HTMLSelectElement>(null)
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
  const variants = availableHouseVariants(settings?.images ?? [], hasCar, hasHeatPump)
  const variant = variants.includes(chosenVariant) ? chosenVariant : variants[0]
  const groups = GROUPS.filter(item => !item.feature || variants.some(name => name.includes(item.feature!)))
  const custom = settings?.images.includes(variant) ?? false
  // Overview ignores saved positions here (activeHousePositions), so show what it draws instead of editable handles
  const locked = !custom && (settings?.images.length ?? 0) > 0
  const shown = locked ? DEFAULT_HOUSE_POSITIONS : draft
  const preview = custom ? `${houseImageUrl(variant)}?v=${imageVersion}` : SCENE_IMAGES[variant]
  const group = groups.find(item => item.name === groupName) ?? groups[0]

  return <div id="house-images" className="house-editor"><h3>Custom house images</h3>
    <p>Replace the Overview artwork with your own PNG or WebP images (up to 10 MB, 5:4 recommended) and move the energy lines to match. All images share one set of line positions, so keep the house features in the same places.</p>
    {error && <p role="alert" className="theme-message">{error}</p>}
    {!settings ? <button type="button" className="button" onClick={() => void refresh(true).catch(() => setError('Unable to load custom house settings.'))}>Retry loading images</button> : <>
      <div className="house-editor-controls">
        <label>Variation <select ref={variantRef} value={variant} onChange={event => setVariant(event.target.value)}>{(['day', 'night'] as const).map(time => <optgroup key={time} label={time === 'day' ? 'Day' : 'Night'}>{variants.filter(name => name.startsWith(`${time}-`)).map(name => <option value={name} key={name}>{describeVariant(name)}{settings.images.includes(name) ? ' (custom)' : ''}</option>)}</optgroup>)}</select></label>
        <span className="house-variant-state">{custom ? 'Custom image' : 'Original artwork'}</span>
        <span className="house-image-actions">
          <label className={`button house-upload${busy ? ' is-disabled' : ''}`}>{custom ? 'Replace image' : 'Upload image'}<input className="visually-hidden" type="file" accept="image/png,image/webp" disabled={busy} onChange={event => { upload(event.target.files?.[0]); event.target.value = '' }} /></label>
          {custom && <button type="button" className="button" disabled={busy} onClick={() => void request(houseImageUrl(variant), { method: 'DELETE' }).then(() => variantRef.current?.focus())}>Remove image</button>}
        </span>
      </div>
      <div className="house-editor-controls">
        <label>Line <select value={group.name} onChange={event => setGroupName(event.target.value)}>{groups.map(item => <option value={item.name} key={item.name}>{item.name}</option>)}</select></label>
        {!locked && <small>Drag the points, or focus one and use the arrow keys (Shift moves further).</small>}
      </div>
      <div className="house-preview"><img src={preview} alt={`${describeVariant(variant)}, ${custom ? 'custom image' : 'original artwork'}`} /><svg ref={svgRef} viewBox="0 0 1500 1200" preserveAspectRatio="none" role="group" aria-label="Line position editor" onPointerMove={movePoint} onPointerUp={() => { dragging.current = null }} onPointerCancel={() => { dragging.current = null }}>
        {group.keys.length > 1 && <polyline points={group.keys.map(key => `${shown[key].x},${shown[key].y}`).join(' ')} />}
        {group.keys.map((key, index) => <g key={key}>
          {locked ? <circle className="is-locked" cx={shown[key].x} cy={shown[key].y} r="12" /> : <circle cx={draft[key].x} cy={draft[key].y} r="18" tabIndex={0} role="button" aria-label={`${group.name} ${group.keys.length === 1 ? 'endpoint' : ['start', 'bend', 'end'][index]}, position ${draft[key].x}, ${draft[key].y}`} onKeyDown={event => keyboardMove(event, key)} onPointerDown={event => { dragging.current = key; event.currentTarget.setPointerCapture(event.pointerId); event.preventDefault() }} />}
          <text x={shown[key].x} y={shown[key].y - 28} textAnchor="middle" aria-hidden="true">{group.keys.length === 1 ? 'Endpoint' : ['Start', 'Bend', 'End'][index]}</text>
        </g>)}
      </svg></div>
      {locked && <p className="house-preview-note">Overview uses the original line positions for this variation while any custom image is uploaded. Upload an image for it, or choose a variation with one, to adjust the lines.</p>}
      <div className="house-editor-actions"><span role="status">{dirty ? 'Unsaved position changes' : 'Positions saved'}</span>
        <button type="button" className="button" disabled={busy} onClick={() => void request('../api/house/positions', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ positions: null }) }, true)}>Reset positions</button>
        <button type="button" className="button" disabled={!dirty || busy} onClick={() => setDraft(clonePositions(savedPositions))}>Cancel</button>
        <button type="button" className="button is-primary" disabled={!dirty || busy} onClick={() => void request('../api/house/positions', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ positions: draft }) }, true)}>Save positions</button>
      </div>
      <button type="button" className="button is-danger house-reset-all" disabled={busy} onClick={() => setConfirmingReset(true)}>Reset all customisations</button>
      {confirmingReset && <ConfirmDialog title="Reset customisations" confirmLabel="Reset" onConfirm={() => void request('../api/house', { method: 'DELETE' }, true)} onClose={() => setConfirmingReset(false)}><p>Remove all custom house images and reset their line positions?</p></ConfirmDialog>}
    </>}
  </div>
}
