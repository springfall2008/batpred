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
  /** Extra information about the status, such as the traceback of an error. */
  debug?: string
  /** False when Predbat isn't running normally, null while it is still starting. */
  healthy?: boolean | null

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
