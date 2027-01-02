import { useEffect, useState } from 'react'

import Modal from './Modal'
import { filterEntities, type EntitySummary } from '../utils/entities'

import './ComponentEntities.css'

/** The most matches to list: an installation can have thousands of entities. */
const MAX_MATCHES = 100

type EntityPickerProps = {
  chosen: string[]
  onChoose: (entity_id: string) => void
  onClose: () => void
  title?: string
  /** Offer only Home Assistant's entities, without the choice of Predbat's own. */
  homeAssistant?: boolean
  /** Offer only entities of one kind, such as weather. */
  domain?: string
}

/** Choose one more entity, from Predbat's own or all of Home Assistant's. */
export default function EntityPicker({ chosen, onChoose, onClose, title = 'Add an entity', homeAssistant = false, domain }: EntityPickerProps) {
  const [showAll, setShowAll] = useState(homeAssistant)
  const [entities, setEntities] = useState<EntitySummary[] | null>(null)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')

  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const response = await fetch(`../api/entities${showAll ? '?all=1' : ''}`, { cache: 'no-store' })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const result = await response.json() as EntitySummary[]
        if (cancelled) return
        // A setting can be listed twice: as an entity and under Config Settings
        setEntities([...new Map(result.map((entity) => [entity.id, entity])).values()])
        setError('')
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Unknown error')
      }
    }
    load()
    return () => { cancelled = true }
  }, [showAll])

  const matches = filterEntities(entities ?? [], {}, search).filter(({ id }) => !chosen.includes(id) && (!domain || id.startsWith(`${domain}.`)))

  return (
    <Modal title={title} onClose={onClose} wide>
      <div className="component-entities entity-picker">
        <input type="search" value={search} placeholder="Search name or ID…" aria-label="Search entities" autoComplete="off" onChange={(event) => setSearch(event.target.value)} />
        {!homeAssistant && <label><input type="checkbox" checked={showAll} onChange={(event) => setShowAll(event.target.checked)} /> Show all Home Assistant entities</label>}
        {error && <div className="component-entities-message is-error" role="alert">Unable to load entities: {error}</div>}
        {!entities && !error && <p className="component-entities-message">Loading…</p>}
        {entities && matches.length === 0 && <p className="component-entities-message">No entities match your search.</p>}
        <ul>
          {matches.slice(0, MAX_MATCHES).map(({ id, name }) => <li key={id}><button type="button" onClick={() => onChoose(id)}><strong>{name}</strong><code>{id}</code></button></li>)}
        </ul>
        {matches.length > MAX_MATCHES && <p className="component-entities-message">Showing {MAX_MATCHES} of {matches.length}. Search to narrow the list.</p>}
      </div>
    </Modal>
  )
}
