import { useCallback, useEffect, useId, useRef, useState } from 'react'
import type { CSSProperties, FormEvent } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import type { IconDefinition } from '@fortawesome/fontawesome-svg-core'
import { faCheck, faChevronDown, faChevronUp, faCube, faFireBurner, faPen, faPlug, faPlus, faShirt, faTemperatureHigh, faUtensils, faWind } from '@fortawesome/free-solid-svg-icons'

import Modal from '../components/Modal'
import { parseNumberInput } from '../utils/numberInput'
import { pollWhileVisible } from '../utils/polling'

import './AppliancesPage.css'

/** One use of an appliance: the kWh it takes and the hours it runs for. */
type ApplianceUse = { name: string; energy: number; hours: number }

type AppliancesData = {
  revision: number
  /** planned holds the kWh in the forecast for each part of the day that is ticked, and ends the time of any that don't end with it. */
  appliances: (ApplianceUse & { planned: Record<string, number>; ends: Record<string, string> })[]
  /** The parts of the day that can be ticked, soonest first. */
  slots: { id: string; label: string; hours: string }[]
  /** Loads in the forecast that no box stands for, such as one from apps.yaml or an automation. */
  others: { name: string; when: string; energy: number; removable: boolean }[]
}

const POLL_MS = 30_000

// Matched on the name, so an appliance that is added or renamed gets a fitting icon too. Dish goes before wash.
const ICONS: [RegExp, IconDefinition][] = [
  [/dish/i, faUtensils],
  [/wash|laundry/i, faShirt],
  [/dry/i, faWind],
  [/hob|stove|cook/i, faFireBurner],
  [/oven|fryer|grill/i, faTemperatureHigh],
  [/3d|print/i, faCube],
]

const applianceIcon = (name: string) => ICONS.find(([pattern]) => pattern.test(name))?.[1] ?? faPlug
const formatEnergy = (energy: number) => `${Number(energy.toFixed(2))} kWh`
const errorMessage = (reason: unknown) => reason instanceof Error ? reason.message : String(reason)

/** Call the appliances API. Every call answers with the whole page's data, and a refusal with the reason as text. */
async function request(path = '', method = 'GET', body?: object): Promise<AppliancesData> {
  const response = await fetch(`../api/appliances${path}`, {
    method, cache: 'no-store', ...(body && { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`)
  return await response.json() as AppliancesData
}

/** Add an appliance, or change or delete one that is in the list. onSave gets null to delete it, and rejects with the reason if it can't be saved. */
function ApplianceDialog({ appliance, onSave, onClose }: { appliance?: ApplianceUse; onSave: (use: ApplianceUse | null) => Promise<void>; onClose: () => void }) {
  const id = useId()
  const [name, setName] = useState(appliance?.name ?? '')
  const [energy, setEnergy] = useState(appliance ? String(appliance.energy) : '')
  const [hours, setHours] = useState(appliance ? String(appliance.hours) : '')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  async function save(use: ApplianceUse | null) {
    setSaving(true)
    setError('')
    try {
      await onSave(use)
    } catch (reason) {
      setError(errorMessage(reason))
      setSaving(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    const energyValue = parseNumberInput(energy), hoursValue = parseNumberInput(hours)
    if (!name.trim() || energyValue === null || hoursValue === null) {
      setError('Enter a name, the energy and how long it runs.')
      return
    }
    void save({ name: name.trim(), energy: energyValue, hours: hoursValue })
  }

  return (
    <Modal
      title={appliance ? `Edit ${appliance.name}` : 'Add an appliance'}
      onClose={onClose}
      footer={
        <>
          {appliance && <button type="button" className="button is-danger appliance-delete" disabled={saving} onClick={() => void save(null)}>Delete</button>}
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="is-primary" form={id} disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
        </>
      }
    >
      <form id={id} className="appliance-form" onSubmit={submit} noValidate>
        <label>Name<input type="text" name="name" autoFocus={!appliance} autoComplete="off" maxLength={30} value={name} onChange={(event) => setName(event.target.value)} /></label>
        <label>Energy for one use (kWh)<input type="text" name="energy" inputMode="decimal" autoComplete="off" aria-describedby={`${id}-energy`} value={energy} onChange={(event) => setEnergy(event.target.value)} /></label>
        <p id={`${id}-energy`}>Power in kW × hours. A 2 kW oven on for an hour and a half uses about 3 kWh.</p>
        <label>Runs for (hours)<input type="text" name="hours" inputMode="decimal" autoComplete="off" value={hours} onChange={(event) => setHours(event.target.value)} /></label>
        {error && <p className="appliances-error" role="alert">{error}</p>}
      </form>
    </Modal>
  )
}

/** The appliances the user expects to use, ticked for a rough part of the day so the plan allows for them. */
export default function AppliancesPage({ onPlanned }: { onPlanned?: () => void }) {
  const [data, setData] = useState<AppliancesData | null>(null)
  const [loadError, setLoadError] = useState('')
  const [changeError, setChangeError] = useState('')
  // Boxes waiting for Predbat's answer, by appliance and part of the day, with the state they were just given
  const [waiting, setWaiting] = useState<Record<string, { planned: boolean }>>({})
  // The appliance whose boxes are shown in the narrow layout, which has room for one at a time
  const [open, setOpen] = useState('')
  // The list as it was when the dialog opened, so saving can't overwrite a change made somewhere else since
  const [editing, setEditing] = useState<{ data: AppliancesData; index: number } | null>(null)
  const queue = useRef(Promise.resolve())
  const changes = useRef(0)

  const load = useCallback(async () => {
    const before = changes.current
    try {
      const next = await request()
      // A change made since this was asked for may not be in the answer
      if (changes.current !== before) return
      setData(next)
      setLoadError('')
    } catch (reason) {
      setLoadError(`Unable to load the appliances. ${errorMessage(reason)}`)
    }
  }, [])

  useEffect(() => {
    void load()
    return pollWhileVisible(() => void load(), POLL_MS)
  }, [load])

  /** Send a change once any sent before it is done, so that a slow answer can't undo a later change on screen. */
  function send(path: string, method: string, body?: object) {
    changes.current += 1
    const sent = queue.current
      .then(() => request(path, method, body))
      .finally(() => { changes.current += 1 })
      .then((answer) => {
        setData(answer)
        setChangeError('')
        onPlanned?.()
      })
    // A change is often refused because the page was out of date, so show what Predbat has now
    queue.current = sent.catch(load)
    return sent
  }

  const change = (path: string, method: string, body?: object) => send(path, method, body).catch((reason) => setChangeError(errorMessage(reason)))

  function tick(appliance: string, slot: string, planned: boolean) {
    const box = `${appliance}/${slot}`
    const latest = { planned }
    setWaiting((current) => ({ ...current, [box]: latest }))
    void change('/plan', 'POST', { appliance, slot, planned }).then(() => setWaiting((current) => {
      const { [box]: last, ...rest } = current
      // Pressed again in the meantime, so it is that change the box is waiting for
      return last === latest ? rest : current
    }))
  }

  async function save(use: ApplianceUse | null) {
    if (!editing) return
    const appliances = editing.data.appliances.map(({ name, energy, hours }) => ({ name, energy, hours }))
    appliances.splice(editing.index, 1, ...(use ? [use] : []))
    await send('', 'POST', { revision: editing.data.revision, appliances })
    setEditing(null)
  }

  const error = changeError || loadError
  const total = data?.appliances.flatMap((appliance) => Object.values(appliance.planned)).reduce((sum, energy) => sum + energy, 0) ?? 0

  return (
    <section className="appliances-page">
      <header>
        <h1>Appliances</h1>
        <p>Tick what you expect to use and roughly when you'll start it, and Predbat plans the battery around it.</p>
      </header>

      {error && <p className="appliances-panel appliances-error" role="alert">{error}</p>}
      {!data && !error && <p className="appliances-panel" role="status">Loading appliances…</p>}

      {data && (
        <div className="appliances-panel" style={{ '--slots': data.slots.length } as CSSProperties}>
          <div className="appliances-heading">
            <h2>What are you going to use?</h2>
            <button type="button" className="button" onClick={() => setEditing({ data, index: data.appliances.length })}><FontAwesomeIcon icon={faPlus} /> Add appliance</button>
          </div>

          {/* The column headings of the wide layout. Each box carries the same words for the narrow one and for screen readers. */}
          <div className="appliance-columns" aria-hidden="true">
            {data.slots.map((slot) => <span key={slot.id}>{slot.label}<small>{slot.hours}</small></span>)}
          </div>
          <ul className="appliance-list">
            {data.appliances.map((appliance, index) => {
              const isOpen = open === appliance.name
              const boxes = data.slots.map((slot) => ({ ...slot, energy: appliance.planned[slot.id], ends: appliance.ends[slot.id], ticked: waiting[`${appliance.name}/${slot.id}`]?.planned ?? slot.id in appliance.planned }))
              const when = boxes.filter((box) => box.ticked).map(({ label, ends }) => ends ? `${label} (ends ${ends})` : label).join(', ')
              return (
                <li key={appliance.name} className={isOpen ? 'is-open' : undefined}>
                  <div className="appliance-name">
                    <span className="appliance-icon"><FontAwesomeIcon icon={applianceIcon(appliance.name)} /></span>
                    <span>
                      {appliance.name}
                      <small>{formatEnergy(appliance.energy)} over {appliance.hours} {appliance.hours === 1 ? 'hour' : 'hours'}</small>
                      {when && <small className="appliance-when"><FontAwesomeIcon icon={faCheck} /> {when}</small>}
                    </span>
                    <button type="button" className="button" aria-label={`Edit ${appliance.name}`} title={`Edit ${appliance.name}`} onClick={() => setEditing({ data, index })}><FontAwesomeIcon icon={faPen} /></button>
                    <button type="button" className="appliance-toggle" aria-expanded={isOpen} aria-label={`Choose when to use ${appliance.name}`} onClick={() => setOpen(isOpen ? '' : appliance.name)}><FontAwesomeIcon icon={isOpen ? faChevronUp : faChevronDown} /></button>
                  </div>
                  {boxes.map(({ id, label, hours, energy, ends, ticked }) => (
                    <label key={id} className="appliance-slot">
                      <input type="checkbox" checked={ticked} onChange={() => tick(appliance.name, id, !ticked)} />
                      <span className="visually-hidden">{appliance.name}: </span>
                      <span className="appliance-slot-when">{label}<small>{hours}</small></span>
                      {ticked && <span className="appliance-slot-energy">{formatEnergy(energy ?? appliance.energy)}{ends && <small>ends {ends}</small>}</span>}
                    </label>
                  ))}
                </li>
              )
            })}
          </ul>
          {data.appliances.length === 0 && <p>No appliances yet. Add one to plan for it.</p>}

          <p className="appliances-total" role="status">{total ? <>Added to the forecast: <strong>{formatEnergy(total)}</strong></> : 'Nothing added to the forecast.'}</p>
          <p className="appliances-note">Your usual use is already in the forecast, so tick only what is extra to a normal day. The energy is spread over the part of the day you pick, as the exact time isn't known.</p>
        </div>
      )}

      {data && data.others.length > 0 && (
        <div className="appliances-panel">
          <h2>Also in the forecast</h2>
          <ul className="appliance-others">
            {data.others.map((load) => (
              <li key={load.name}>
                <span>{load.name}<small>{load.when} · {formatEnergy(load.energy)}</small></span>
                {load.removable
                  ? <button type="button" className="button" onClick={() => void change(`/plan?name=${encodeURIComponent(load.name)}`, 'DELETE')}>Remove<span className="visually-hidden"> {load.name}</span></button>
                  : <small>Set in apps.yaml</small>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {editing && <ApplianceDialog appliance={editing.data.appliances[editing.index]} onSave={save} onClose={() => setEditing(null)} />}
    </section>
  )
}
