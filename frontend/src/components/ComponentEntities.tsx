import { useEffect, useState } from 'react'

import Modal from './Modal'

import './ComponentEntities.css'

type ComponentEntity = { entity_id: string, friendly_name: string, state: string, unit_of_measurement: string }

/** An entity's state with its unit. Home Assistant data can carry '?' or 'None' for a missing unit. */
function stateText({ state, unit_of_measurement: unit }: ComponentEntity) {
  return unit && unit !== '?' && unit !== 'None' ? `${state} ${unit}` : state
}

type ComponentEntitiesProps = {
  componentName: string
  eventFilter: string
  onClose: () => void
}

/** List the entities a component provides, with their state and a link to each one's history and controls. */
export default function ComponentEntities({ componentName, eventFilter, onClose }: ComponentEntitiesProps) {
  const [entities, setEntities] = useState<ComponentEntity[] | null>(null)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')

  useEffect(() => {
    let cancelled = false
    async function load() {
      try {
        const response = await fetch(`../component_entities?filter=${encodeURIComponent(eventFilter)}`, { cache: 'no-store' })
        const result = await response.json() as { entities?: ComponentEntity[], error?: string }
        if (!response.ok || !result.entities) throw new Error(result.error ?? `HTTP ${response.status}`)
        if (!cancelled) setEntities(result.entities)
      } catch (reason) {
        if (!cancelled) setError(reason instanceof Error ? reason.message : 'Unknown error')
      }
    }
    load()
    return () => { cancelled = true }
  }, [eventFilter])

  const query = search.trim().toLowerCase()
  const visible = (entities ?? []).filter((entity) => `${entity.entity_id} ${entity.friendly_name} ${stateText(entity)}`.toLowerCase().includes(query))

  return (
    <Modal title={`${componentName} · entities`} onClose={onClose} wide>
      {error && <div className="component-entities-message is-error" role="alert">Unable to load entities: {error}</div>}
      {!entities && !error && <p className="component-entities-message">Loading…</p>}
      {entities?.length === 0 && <p className="component-entities-message">This component has no entities.</p>}
      {entities && entities.length > 0 && (
        <div className="component-entities">
          <input type="search" value={search} placeholder="Search name, ID or state…" aria-label="Search entities" autoComplete="off" onChange={(event) => setSearch(event.target.value)} />
          {visible.length === 0 ? <p className="component-entities-message">No entities match your search.</p> : (
            <table>
              <thead><tr><th scope="col">Entity</th><th scope="col">State</th></tr></thead>
              <tbody>
                {visible.map((entity) => (
                  <tr key={entity.entity_id}>
                    <td>
                      <strong>{entity.friendly_name}</strong>
                      <a href={`../entity?entity_id=${encodeURIComponent(entity.entity_id)}`}>{entity.entity_id}</a>
                    </td>
                    <td>{stateText(entity)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </Modal>
  )
}
