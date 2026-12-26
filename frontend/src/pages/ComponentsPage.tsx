import { useCallback, useEffect, useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleInfo, faPen, faRotate, faServer } from '@fortawesome/free-solid-svg-icons'

import ComponentDiscovery from '../components/ComponentDiscovery'
import ComponentEditor from '../components/ComponentEditor'
import ComponentEntities from '../components/ComponentEntities'
import Popup from '../components/Popup'
import { pollWhileVisible } from '../utils/polling'
import { withSessionStorage } from '../utils/uiNavigation'

import './ComponentsPage.css'

type ComponentStatus = 'active' | 'error' | 'disabled'

type ComponentSetting = {
  name: string
  required: boolean
  value: string
}

type ComponentInfo = {
  id: string
  name: string
  status: ComponentStatus
  can_restart: boolean
  last_updated: string
  error: string | null
  error_count: number | null
  entity_count: number | null
  event_filter: string | null
  settings: ComponentSetting[]
  discovery: string | null
}

type ComponentsResponse = { components: ComponentInfo[] }

const STATUS_LABELS: Record<ComponentStatus, string> = {
  active: 'Active',
  error: 'Error',
  disabled: 'Disabled'
}

/** Show component health, edit each component's settings and show what it discovered. */
export default function ComponentsPage() {
  const [components, setComponents] = useState<ComponentInfo[]>([])
  const [showDisabled, setShowDisabled] = useState(() => withSessionStorage((storage) => storage.getItem('showDisabledComponents') === 'true', false))
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [restarting, setRestarting] = useState('')
  const [notice, setNotice] = useState('')
  const [editing, setEditing] = useState<ComponentInfo | null>(null)
  const [discovering, setDiscovering] = useState<ComponentInfo | null>(null)
  const [listing, setListing] = useState<ComponentInfo | null>(null)

  const load = useCallback(async () => {
    try {
      const response = await fetch('../api/components', { cache: 'no-store' })
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      const data = await response.json() as ComponentsResponse
      setComponents(data.components)
      setError('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to load components')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- initial API load
    load()
    return pollWhileVisible(load, 60000)
  }, [load])

  function updateShowDisabled(checked: boolean) {
    setShowDisabled(checked)
    withSessionStorage((storage) => storage.setItem('showDisabledComponents', String(checked)), undefined)
  }

  async function restart(component: ComponentInfo) {
    setRestarting(component.id)
    setError('')
    try {
      const body = new URLSearchParams({ component: component.id })
      const response = await fetch('../component_restart', { method: 'POST', body })
      const result = await response.json() as { message?: string }
      if (!response.ok) throw new Error(result.message ?? `HTTP ${response.status}`)
      await load()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to restart component')
    } finally {
      setRestarting('')
    }
  }

  const closeEditor = useCallback(() => setEditing(null), [])
  const closeDiscovery = useCallback(() => setDiscovering(null), [])
  const closeEntities = useCallback(() => setListing(null), [])

  function saved(message: string) {
    setEditing(null)
    setNotice(message)
    // Predbat restarts to apply the change, so give it a moment before asking for fresh status
    window.setTimeout(load, 1000)
  }

  const counts = components.reduce<Record<ComponentStatus, number>>(
    (result, component) => ({ ...result, [component.status]: result[component.status] + 1 }),
    { active: 0, error: 0, disabled: 0 }
  )
  const visibleComponents = showDisabled ? components : components.filter((component) => component.status !== 'disabled')

  return (
    <section className="components-page">
      <header className="components-page-header">
        <div>
          <h1>Components</h1>
          <p>Health and configuration for Predbat integrations and services.</p>
        </div>
        <button type="button" className="button" onClick={load}>
          <FontAwesomeIcon icon={faRotate} /> Refresh
        </button>
      </header>

      <div className="component-summary" role="group" aria-label="Component status summary">
        {(['error', 'active', 'disabled'] as ComponentStatus[]).map((status) => (
          <div className={`is-${status}`} key={status}>
            <strong>{counts[status]}</strong>
            <span>{STATUS_LABELS[status]}</span>
          </div>
        ))}
        <label>
          <input type="checkbox" checked={showDisabled} onChange={(event) => updateShowDisabled(event.target.checked)} />
          Show disabled components
        </label>
      </div>

      {notice && <div className="components-notice" role="status">{notice}</div>}
      {error && <div className="components-error" role="alert">Unable to update components: {error}</div>}
      {loading ? <div className="components-empty">Loading components…</div> : (
        <div className="components-grid">
          {visibleComponents.map((component) => (
            <article className={`component-card is-${component.status}`} key={component.id}>
              <header>
                <span className="component-icon"><FontAwesomeIcon icon={faServer} /></span>
                <div>
                  <h2>{component.name}</h2>
                  <span className={`component-status is-${component.status}`}><i />{STATUS_LABELS[component.status]}</span>
                </div>
                <div className="component-actions">
                  {component.can_restart && (
                    <button type="button" className="button" disabled={restarting === component.id} onClick={() => restart(component)}>
                      <FontAwesomeIcon icon={faRotate} /> {restarting === component.id ? 'Restarting…' : 'Restart'}
                    </button>
                  )}
                  {component.settings.length > 0 ? (
                    <button type="button" className="button" aria-label={`Edit ${component.name}`} title="Edit component configuration" onClick={() => setEditing(component)}>
                      <FontAwesomeIcon icon={faPen} /> Edit
                    </button>
                  ) : (
                    // aria-disabled, not disabled, so that hover, focus and a tap still open the popup
                    <button type="button" className="button" aria-label={`Edit ${component.name}`} aria-disabled="true" aria-describedby={`nothing-to-edit-${component.id}`}>
                      <FontAwesomeIcon icon={faPen} /> Edit
                      <Popup id={`nothing-to-edit-${component.id}`}>There is nothing to edit for this component.</Popup>
                    </button>
                  )}
                  {component.discovery !== null && (
                    <button type="button" className="button" aria-label={`Discovery info for ${component.name}`} title="Show what this component discovered" onClick={() => setDiscovering(component)}>
                      <FontAwesomeIcon icon={faCircleInfo} />
                    </button>
                  )}
                </div>
              </header>

              <dl className="component-meta">
                <div><dt>Last updated</dt><dd>{component.last_updated || 'Never'}</dd></div>
                {component.error_count !== null && <div><dt>Errors</dt><dd className={component.error_count ? 'is-error' : ''}>{component.error_count}</dd></div>}
                {component.entity_count !== null && (
                  <div>
                    <dt>Entities</dt>
                    <dd>
                      {component.event_filter && component.entity_count > 0 ? (
                        <button type="button" aria-label={`${component.entity_count}: show the entities of ${component.name}`} onClick={() => setListing(component)}>{component.entity_count}</button>
                      ) : component.entity_count}
                    </dd>
                  </div>
                )}
              </dl>

              {component.error && <p className="component-error-detail">{component.error}</p>}

              {component.discovery !== null && (
                <p className="component-discovery-line">
                  <span>Discovery</span>
                  <button type="button" onClick={() => setDiscovering(component)}>{component.discovery}</button>
                </p>
              )}

              {component.settings.length > 0 && (
                <details>
                  <summary>Configuration ({component.settings.length})</summary>
                  <div className="component-settings">
                    {component.settings.map((setting) => (
                      <div key={setting.name}>
                        <span>{setting.name}{setting.required && <em>Required</em>}</span>
                        <strong>{setting.value}</strong>
                      </div>
                    ))}
                  </div>
                </details>
              )}
            </article>
          ))}
        </div>
      )}

      {editing && <ComponentEditor componentId={editing.id} componentName={editing.name} onClose={closeEditor} onSaved={saved} />}
      {discovering && <ComponentDiscovery componentId={discovering.id} componentName={discovering.name} onClose={closeDiscovery} />}
      {listing?.event_filter && <ComponentEntities componentName={listing.name} eventFilter={listing.event_filter} onClose={closeEntities} />}
    </section>
  )
}
