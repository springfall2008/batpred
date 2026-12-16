import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'
import { faCircleArrowUp } from '@fortawesome/free-solid-svg-icons'

import { formatUptime } from '../utils/metrics'

import './StatusCard.css'

type StatusCardProps = {
  status: string
  mode: string
  version: string
  latestVersion: string | null
  updateAvailable: boolean
  updating: boolean

  lastUpdated: string | null
  lastStarted: string | null
  now: number

  configOk: boolean

  active: boolean
  readOnly: boolean

  onModeChange: (value: string) => void
  onActiveChange: (value: boolean) => void
  onReadOnlyChange: (value: boolean) => void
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
  mode,
  version,
  latestVersion,
  updateAvailable,
  updating,
  lastUpdated,
  lastStarted,
  now,
  configOk,
  active,
  readOnly,
  onModeChange,
  onActiveChange,
  onReadOnlyChange,
  onUpdate
}: StatusCardProps) {
  const statusHealth = getStatusHealth(status)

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

        <div className="status-card-status-row">
          <span className={`status-dot status-${statusHealth}`} />

          <strong className="status-card-status">{status}</strong>
        </div>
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

        {/* Last update */}
        <div className="status-card-detail">
          <span>Plan generated</span>

          <strong>{formatTimeAgo(lastUpdated)}</strong>
        </div>

        {/* Time since Predbat last started */}
        <div className="status-card-detail">
          <span>Uptime</span>

          <strong>{formatUptime(lastStarted, new Date(now))}</strong>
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

        {/* Config health */}
        <div className="status-control-row">
          <div className="status-control-text">
            <span className="status-control-label">Config</span>

            <span className={`status-control-description${configOk ? '' : ' is-error'}`}>{configOk ? 'OK' : 'Error'}</span>
          </div>
        </div>
      </div>
    </section>
  )
}

export default StatusCard
