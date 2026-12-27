import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faXmark } from '@fortawesome/free-solid-svg-icons'

import EntityControl from './EntityControl'
import { formatPlanTime } from '../utils/planTime'
import { isSelected, type EntitySelection, type HistoryEntity } from '../utils/entityHistory'

type EntityHistoryCardProps = {
  entity: HistoryEntity
  /** Everything chosen on the page, for this entity and others. */
  selections: EntitySelection[]
  onSelect: (selections: EntitySelection[]) => void
  onSaved: () => void
  timezone?: string
}

/** An entity's state, its control if it has one, and a choice of what to show: its state, its attributes or both. */
export default function EntityHistoryCard({ entity, selections, onSelect, onSaved, timezone }: EntityHistoryCardProps) {
  const { entity_id, name, unit, state, last_updated } = entity
  const own = selections.filter((selection) => selection.entity_id === entity_id)
  const others = selections.length > own.length
  // An attribute the entity no longer has can still be chosen, from its history or an old link
  const attributes = { ...Object.fromEntries(own.flatMap(({ attribute }) => attribute ? [[attribute, '']] : [])), ...entity.attributes }
  const choices: Array<[attribute: string | null, value: string]> = [[null, state ?? ''], ...Object.entries(attributes)]

  function toggle(attribute: string | null) {
    if (!isSelected(own, entity_id, attribute)) {
      onSelect([...selections, { entity_id, attribute }])
    } else if (own.length > 1) {
      onSelect(selections.filter((selection) => selection.entity_id !== entity_id || selection.attribute !== attribute))
    }
  }

  return (
    <section className="entity-history-card entity-history-current" aria-label={name}>
      {others && <h2>{name} <code>{entity_id}</code></h2>}
      {others && <button type="button" className="button entity-history-remove" aria-label={`Remove ${name}`} title="Remove" onClick={() => onSelect(selections.filter((selection) => selection.entity_id !== entity_id))}><FontAwesomeIcon icon={faXmark} /></button>}
      <strong>{state === null ? 'Unavailable' : `${state}${unit ? ` ${unit}` : ''}`}</strong>
      {last_updated && <span>Updated {formatPlanTime(last_updated, timezone, { dateStyle: 'medium', timeStyle: 'short' })}</span>}
      <EntityControl entity={entity} onSaved={onSaved} />
      {choices.length > 1 && (
        <details>
          <summary>Attributes</summary>
          <p>Tick what to show in the history below.</p>
          <ul>
            {choices.map(([attribute, value]) => {
              const checked = isSelected(own, entity_id, attribute)
              return (
                <li key={attribute ?? ''}>
                  <label><input type="checkbox" checked={checked} disabled={checked && own.length === 1} onChange={() => toggle(attribute)} /> {attribute ?? 'State'}</label>
                  <span>{value}</span>
                </li>
              )
            })}
          </ul>
        </details>
      )}
    </section>
  )
}
