import { useState } from 'react'

import { FontAwesomeIcon } from '@fortawesome/react-fontawesome'

import {
  faBug,
  faDownload,
  faFileCode,
  faFileLines,
  faClockRotateLeft,
  faRotateRight,
  faDatabase,
  faChevronDown,
  faChevronUp
} from '@fortawesome/free-solid-svg-icons'

import type { PlanData } from '../types/plan'
import type { PredbatStatus } from '../types/status'
import type { PowerFlowData } from '../types/powerFlow'
import Modal from './Modal'
import RestartDialog from './RestartDialog'

import './DebugPanel.css'

type DebugPanelProps = {
  planData: PlanData | null
  statusData: PredbatStatus
  powerFlowData: PowerFlowData | null
}

function DebugJson({ title, data }: { title: string; data: unknown }) {
  // The panel is always on the dashboard, so only stringify the data while someone has this section open.
  const [open, setOpen] = useState(false)

  return (
    <details className="debug-panel-section" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>

      {open && <pre tabIndex={0} role="region" aria-label="Raw data">{JSON.stringify(data, null, 2)}</pre>}
    </details>
  )
}

export default function DebugPanel({ planData, statusData, powerFlowData }: DebugPanelProps) {
  const [restartOpen, setRestartOpen] = useState(false)
  const [filesOpen, setFilesOpen] = useState(false)

  // Asked in a Modal, like Restart: some WebViews suppress the browser's confirm(), which then always returns false
  const [appsSource, setAppsSource] = useState<'live' | 'file' | null>(null)

  // Mount the raw API sections only while this outer section is open: collapsing it then unmounts them, so a
  // sub-section left expanded inside is not turned into JSON again on every dashboard refresh while hidden.
  const [apiDataOpen, setApiDataOpen] = useState(false)

  /*
   * Download either the live in-memory apps.yaml or the
   * apps.yaml file from disk.
   *
   * Predbat supports masked and unmasked versions of both.
   */
  function downloadApps(source: 'live' | 'file', masked: boolean) {
    setAppsSource(null)

    const endpoint = source === 'live' ? '../debug_apps_live' : '../debug_apps'

    window.location.href = `${endpoint}?masked=${masked ? '1' : '0'}`
  }

  return (
    <section className="debug-panel">
      <div className="debug-panel-header">
        <FontAwesomeIcon icon={faBug} />

        <div>
          <strong>Debug</strong>

          <span>Diagnostic files and developer information</span>
        </div>
      </div>

      <div className="debug-panel-content">
        {/*
         * Restart
         */}
        <div className="debug-action-row debug-action-row-danger">
          <div className="debug-action-icon">
            <FontAwesomeIcon icon={faRotateRight} />
          </div>

          <div className="debug-action-description">
            <strong>Restart Predbat</strong>

            <span>Stop and restart the Predbat process</span>
          </div>

          <button
            type="button"
            className="button is-danger"
            onClick={() => setRestartOpen(true)}
          >
            <FontAwesomeIcon icon={faRotateRight} />

            Restart
          </button>
        </div>

        <button type="button" className="button debug-files-toggle" aria-expanded={filesOpen} aria-controls="debug-files" onClick={() => setFilesOpen(!filesOpen)}>
          <FontAwesomeIcon icon={filesOpen ? faChevronUp : faChevronDown} />
          Debug files
        </button>

        <div id="debug-files" hidden={!filesOpen}>
          {/*
           * apps.yaml
           */}
          <div className="debug-action-row">
            <div className="debug-action-icon">
              <FontAwesomeIcon icon={faFileCode} />
            </div>

            <div className="debug-action-description">
              <strong>apps.yaml</strong>

              <span>Download Predbat configuration</span>
            </div>

            <div className="debug-action-buttons">
              <button type="button" className="button" onClick={() => setAppsSource('live')}>
                <FontAwesomeIcon icon={faDownload} />
                Live
              </button>

              <button type="button" className="button" onClick={() => setAppsSource('file')}>
                <FontAwesomeIcon icon={faDownload} />
                File
              </button>
            </div>
          </div>

          {/*
           * Predbat debug YAML
           */}
          <div className="debug-action-row">
            <div className="debug-action-icon">
              <FontAwesomeIcon icon={faBug} />
            </div>

            <div className="debug-action-description">
              <strong>Predbat debug YAML</strong>

              <span>Generate a diagnostic snapshot</span>
            </div>

            <a className="button" href="../debug_yaml">
              <FontAwesomeIcon icon={faDownload} />
              Create
            </a>
          </div>

          {/*
           * Log file
           */}
          <div className="debug-action-row">
            <div className="debug-action-icon">
              <FontAwesomeIcon icon={faFileLines} />
            </div>

            <div className="debug-action-description">
              <strong>predbat.log</strong>

              <span>Download the current Predbat log</span>
            </div>

            <a className="button" href="../debug_log">
              <FontAwesomeIcon icon={faDownload} />
              Download
            </a>
          </div>

          {/*
           * HTML plan
           */}
          <div className="debug-action-row">
            <div className="debug-action-icon">
              <FontAwesomeIcon icon={faFileCode} />
            </div>

            <div className="debug-action-description">
              <strong>predbat_plan.html</strong>

              <span>Download the current generated plan</span>
            </div>

            <a className="button" href="../debug_plan">
              <FontAwesomeIcon icon={faDownload} />
              Download
            </a>
          </div>

          {/*
           * Debug history
           */}
          <div className="debug-action-row">
            <div className="debug-action-icon">
              <FontAwesomeIcon icon={faClockRotateLeft} />
            </div>

            <div className="debug-action-description">
              <strong>Debug history</strong>

              <span>Download recent debug snapshots</span>
            </div>

            <a className="button" href="../debug_history_download_recent">
              <FontAwesomeIcon icon={faDownload} />
              Download recent
            </a>
          </div>

          {/*
           * HA Companion warning retained from the original UI.
           */}
          <div className="debug-companion-note">
            <strong>Home Assistant Companion app</strong>

            <span>
              File downloads may not save correctly from the Companion app. Files can instead be found
              in
              <code>/config/debug/</code>.
            </span>
          </div>

          {/*
           * Raw data from the new dashboard APIs.
           *
           * This isn't part of the old dashboard but is useful
           * for development, so keep it as a secondary section.
           */}
          <details className="debug-api-data" onToggle={(event) => setApiDataOpen(event.currentTarget.open)}>
            <summary className="debug-api-summary">
              <div className="debug-api-summary-label">
                <FontAwesomeIcon icon={faDatabase} />
                Raw API data
              </div>

              <FontAwesomeIcon icon={faChevronDown} className="debug-api-chevron" />
            </summary>

            {filesOpen && apiDataOpen && (
              <div className="debug-api-data-content">
                <DebugJson title="Status API" data={statusData} />

                <DebugJson title="Plan API" data={planData} />

                <DebugJson title="Power Flow API" data={powerFlowData} />
              </div>
            )}
          </details>
        </div>
      </div>

      {restartOpen && <RestartDialog onClose={() => setRestartOpen(false)} />}

      {appsSource && (
        <Modal
          title="Download apps.yaml"
          onClose={() => setAppsSource(null)}
          footer={
            <>
              <button type="button" onClick={() => setAppsSource(null)}>Cancel</button>
              <button type="button" onClick={() => downloadApps(appsSource, false)}>With credentials</button>
              <button type="button" className="is-primary" onClick={() => downloadApps(appsSource, true)}>Masked</button>
            </>
          }
        >
          <p>Download the {appsSource === 'live' ? 'live' : 'saved'} apps.yaml with credentials masked, or with your real credentials?</p>
          <p>Use the masked file if you are attaching it to a bug report.</p>
        </Modal>
      )}
    </section>
  )
}
