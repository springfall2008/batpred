/** A page a plugin registered with WebInterface.register_page(). */
export type PluginPageSummary = {
  id: string
  title: string
  /** Material Design Icons name, used by the classic menu only. */
  icon: string | null
}

export type PredbatStatus = {
  calculating: boolean
  updating?: boolean
  battery_html: string

  status: string
  detail: string
  debug: string
  // False when a component has died, the last run had errors or the status is over 15 minutes old
  is_running: boolean
  // True after a restart until Predbat reports a status, so the one above is from before it
  refreshing: boolean

  last_updated: string | null
  last_started: string | null

  version: string
  latest_version: string | null
  update_available: boolean

  mode: string
  // True for a dev deploy or git checkout: the Overview then offers a weather preview
  dev_build?: boolean
  read_only: boolean
  status_notify: boolean
  active: boolean
  chat_enabled: boolean
  plugin_pages?: PluginPageSummary[]
  load_ml_enabled: boolean
  predheat_enabled?: boolean

  config_ok: boolean
  config_errors: number
}
