import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleArrowUp } from '@fortawesome/free-solid-svg-icons'

import './StatusCard.css'

type StatusCardProps = {
  status: string
  detail?: string
  debug?: string
  /** False when Predbat isn't running normally, null or missing when that isn't known. */
  healthy?: boolean | null
  mode: string
  version: string
  latestVersion: string | null
  updateAvailable: boolean
  updating: boolean

  lastUpdated: string | null

  configErrors: number

  active: boolean
  readOnly: boolean
  statusNotify: boolean

  onModeChange: (value: string) => void
  onActiveChange: (value: boolean) => void
  onReadOnlyChange: (value: boolean) => void
  onStatusNotifyChange: (value: boolean) => void
  onUpdate: () => void
}

// Relative labels refresh when the parent supplies the next status poll.
function formatTimeAgo(value: string | null) {
  if (!value) return 'Unknown'

  const date = new Date(value)
  const now = new Date()

  const seconds = Math.floor((now.getTime() - date.getTime()) / 1000)

  if (seconds < 60) {
    return 'Just now'
  }

  const minutes = Math.floor(seconds / 60)

  if (minutes < 60) {
    return `${minutes} min ago`
  }

  const hours = Math.floor(minutes / 60)

  if (hours < 24) {
    return `${hours}h ago`
  }

  const days = Math.floor(hours / 24)

  return `${days}d ago`
}

function getStatusHealth(status: string) {
  const normalized = status.trim().toLowerCase()
  if (['', 'unknown', 'unavailable', 'starting', 'pending'].includes(normalized)) return 'unknown'

  if (normalized.includes('error') || normalized.includes('unhealthy')) {
    return 'error'
  }

  if (normalized.includes('warn')) {
    return 'warning'
  }

  return 'ok'
}

function StatusCard({
  status,
  detail = '',
  debug,
  healthy,
  mode,
  version,
  latestVersion,
  updateAvailable,
  updating,
  lastUpdated,
  configErrors,
  active,
  readOnly,
  statusNotify,
  onModeChange,
  onActiveChange,
  onReadOnlyChange,
  onStatusNotifyChange,
  onUpdate
}: StatusCardProps) {
  const reportedHealth = getStatusHealth(status)
  // A warning or error already says what is wrong, so only a status that looks fine needs the flag.
  const unhealthy = healthy === false && reportedHealth === 'ok'
  const statusHealth = unhealthy ? 'error' : reportedHealth

  return (
    <section className="status-card">
      {/* Card heading */}
      <div className="status-card-header">
        <h2>Predbat Status</h2>

        <div className="status-card-version-row">
          <span className="status-card-version">Predbat {version}</span>

          {updateAvailable && (
            <button
              type="button"
              className="status-card-update"
              disabled={updating}
              title={latestVersion ? `Install Predbat ${latestVersion}` : 'Install the latest Predbat update'}
              aria-label={latestVersion ? `Update Predbat to ${latestVersion}` : 'Update Predbat'}
              onClick={onUpdate}
            >
              <FontAwesomeIcon icon={faCircleArrowUp} aria-hidden="true" />
              {updating ? 'Updating' : 'Update'}
            </button>
          )}
        </div>
      </div>

      {/* Current status */}
      <div className="status-card-status-section">
        <span className="status-card-label">Status</span>

        <div className="status-card-status-row" title={debug || undefined}>
          <span className={`status-dot status-${statusHealth}`} />

          <strong className="status-card-status">{status}{unhealthy && ' (unhealthy)'}</strong>

          {detail.trim() && <span className="status-card-status-detail">{detail.trim()}</span>}
        </div>

        {unhealthy && (
          <p className="status-card-unhealthy">
            Predbat isn't running normally. Check <a href="./components">Components</a> and the <a href="./log">Log</a>.
          </p>
        )}
      </div>

      {/* Runtime/status information */}
      <div className="status-card-details">
        {/* Mode */}
        <div className="status-card-detail">
          <span>Mode</span>

          <select
            className="status-card-select"
            name="predbat-mode"
            aria-label="Predbat operating mode"
            value={mode}
            onChange={(event) => onModeChange(event.target.value)}
          >
            <option value="Monitor">Monitor</option>

            <option value="Control SOC only">Control SOC only</option>

            <option value="Control charge">Control charge</option>

            <option value="Control charge & discharge">Control charge & discharge</option>
          </select>
        </div>

        {/* Config health */}
        <div className="status-card-detail">
          <span>Config</span>

          {configErrors > 0
            ? <strong className="is-error"><a href="./apps">{configErrors} {configErrors === 1 ? 'error' : 'errors'}</a></strong>
            : <strong>OK</strong>}
        </div>

        {/* Last update */}
        <div className="status-card-detail">
          <span>Plan generated</span>

          <strong>{formatTimeAgo(lastUpdated)}</strong>
        </div>
      </div>

      {/* Interactive controls */}
      <div className="status-card-controls">
        {/* Predbat calculation/activity state */}
        <div className="status-control-row">
          <div className="status-control-text">
            <span className="status-control-label">Predbat Active</span>

            <span className="status-control-description">{active ? 'Calculating' : 'Idle'}</span>
          </div>

          <label className="toggle-switch">
            <input
              type="checkbox"
              aria-label="Predbat Active"
              checked={active}
              onChange={(event) => onActiveChange(event.target.checked)}
            />
            <span className="toggle-slider" />
          </label>
        </div>

        {/* Read-only mode */}
        <div className="status-control-row">
          <div className="status-control-text">
            <span className="status-control-label">Read Only</span>

            <span className="status-control-description">{readOnly ? 'Enabled' : 'Disabled'}</span>
          </div>

          <label className="toggle-switch">
            <input
              type="checkbox"
              aria-label="Read Only"
              checked={readOnly}
              onChange={(event) => onReadOnlyChange(event.target.checked)}
            />
            <span className="toggle-slider" />
          </label>
        </div>

        {/* Phone notifications when Predbat changes state */}
        <div className="status-control-row">
          <div className="status-control-text">
            <span className="status-control-label">Status Notify</span>

            <span className="status-control-description">{statusNotify ? 'Enabled' : 'Disabled'}</span>
          </div>

          <label className="toggle-switch">
            <input
              type="checkbox"
              aria-label="Status Notify"
              checked={statusNotify}
              onChange={(event) => onStatusNotifyChange(event.target.checked)}
            />
            <span className="toggle-slider" />
          </label>
        </div>
      </div>
    </section>
  )
}

export default StatusCard
