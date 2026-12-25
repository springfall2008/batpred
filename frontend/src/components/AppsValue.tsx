import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faPen, faPlus, faRotateLeft, faTrash } from '@fortawesome/free-solid-svg-icons'

import { COMPARE_LIST, nodeLabel, nodeText, pendingAdds, type AppsChanges, type AppsNode } from '../utils/appsSettings'

export type AppsActions = {
  edit: (node: AppsNode) => void
  toggle: (node: AppsNode, value: boolean) => void
  remove: (node: AppsNode) => void
  undo: (key: string) => void
  add: (node: AppsNode) => void
}

type AppsValueProps = {
  node: AppsNode
  label: string
  changes: AppsChanges
  /** Left out for values that can only be read. */
  actions?: AppsActions
}

/** What a value holds now: its text, what a template stands for, and the live state of an entity. */
function CurrentValue({ node }: { node: AppsNode }) {
  if (node.secret) return <span className="apps-secret">Hidden</span>
  return (
    <span className="apps-current">
      {node.entity_id && !node.hidden
        ? <a href={`./entity?entity_id=${encodeURIComponent(node.entity_id)}`}>{nodeText(node)}</a>
        : <span>{nodeText(node) || '(empty)'}</span>}
      {node.resolved !== undefined && node.resolved !== node.value && <small>Resolves to {node.resolved}</small>}
      {node.state !== undefined && <small>Now {node.state} {node.unit}</small>}
      {node.missing && <small className="apps-warning">{node.entity_id ? 'Predbat can’t find this entity' : 'Predbat can’t resolve this value'}</small>}
    </span>
  )
}

/** One apps.yaml value with its controls, and everything nested in it. */
export default function AppsValue({ node, label, changes, actions }: AppsValueProps) {
  if (node.children) {
    const isList = node.type === 'list'
    const adding = pendingAdds(changes, node)
    return (
      <div className="apps-nested">
        {!node.children.length && !adding.length && <p className="apps-empty">Empty</p>}
        <ul>
          {node.children.map((child) => {
            const childLabel = nodeLabel(child)
            const name = `${label} ${childLabel}`
            const deleted = changes[`${child.path}#delete`]
            return (
              <li key={child.path} className={`${child.children ? 'is-group' : ''} ${deleted ? 'is-deleted' : changes[child.path] ? 'is-changed' : ''}`}>
                <span className="apps-label">{childLabel}</span>
                {deleted ? <span className="apps-note">Will be deleted</span> : <AppsValue node={child} label={name} changes={changes} actions={actions} />}
                {actions && (deleted
                  ? <button type="button" className="apps-button" aria-label={`Undo deleting ${name}`} onClick={() => actions.undo(`${child.path}#delete`)}><FontAwesomeIcon icon={faRotateLeft} /> Undo</button>
                  : <button type="button" className="apps-button apps-delete" aria-label={`Delete ${name}`} onClick={() => actions.remove(child)}><FontAwesomeIcon icon={faTrash} /><span>Delete</span></button>)}
              </li>
            )
          })}
          {adding.map(({ key, name, value }) => (
            <li key={key} className="is-changed">
              <span className="apps-label">{name || 'New item'}</span>
              <pre>{value}</pre>
              <button type="button" className="apps-button" aria-label={`Remove the new ${name || 'item'} from ${label}`} onClick={() => actions?.undo(key)}><FontAwesomeIcon icon={faRotateLeft} /> Remove</button>
            </li>
          ))}
        </ul>
        {actions && <button type="button" className="apps-button" onClick={() => actions.add(node)} aria-label={`Add to ${label}`}><FontAwesomeIcon icon={faPlus} /> {node.path === COMPARE_LIST ? 'Add tariff' : isList ? 'Add item' : 'Add setting'}</button>}
      </div>
    )
  }

  const change = changes[node.path]
  if (node.type === 'boolean') {
    const checked = change ? change.newValue === 'true' : Boolean(node.value)
    return (
      <label className="config-switch apps-scalar">
        <input type="checkbox" aria-label={label} checked={checked} disabled={!actions} onChange={(event) => actions?.toggle(node, event.target.checked)} />
        <i aria-hidden="true" /><span>{String(checked)}</span>
      </label>
    )
  }
  return (
    <div className="apps-scalar">
      {change ? <span className="apps-current"><strong>{node.secret ? 'New value set' : change.newValue}</strong>{!node.secret && <small>Was {nodeText(node) || '(empty)'}</small>}</span> : <CurrentValue node={node} />}
      {actions && node.type !== 'other' && <button type="button" className="apps-button" aria-label={`Edit ${label}`} onClick={() => actions.edit(node)}><FontAwesomeIcon icon={faPen} /> Edit</button>}
      {actions && change && <button type="button" className="apps-button" aria-label={`Undo changing ${label}`} onClick={() => actions.undo(node.path)}><FontAwesomeIcon icon={faRotateLeft} /> Undo</button>}
    </div>
  )
}
