import { Chart, type ChartEvent, type Plugin } from 'chart.js'
import zoomPlugin from 'chartjs-plugin-zoom'

import { refreshChartTable, toggleChartTable } from './chartTable'
import { formatPlanTime } from './planTime'

import './chartZoom.css'

const chartZoomHint = 'Hold Ctrl and scroll, or pinch, to zoom. Drag sideways to pan. Double-click to reset. Keyboard: + and - zoom, left and right arrows pan, Home resets.'
type ScaleRange = { min?: number; max?: number }

const savedZoomRanges = new WeakMap<HTMLCanvasElement, Record<string, ScaleRange>>()
const resettingCharts = new WeakSet<Chart>()
const keyboardHandlers = new WeakMap<Chart, (event: KeyboardEvent) => void>()

/** Format a chart time in the plan's time zone; zoom may produce intermediate ticks outside the original timestamp range. */
export function formatChartTimestamp(value: unknown, options: Intl.DateTimeFormatOptions, timezone?: string): string {
  const timestamp = Number(value)
  const isValidDate = Number.isFinite(timestamp) && Math.abs(timestamp) <= 8.64e15
  return isValidDate ? formatPlanTime(timestamp, options.timeZone ?? timezone, options) : ''
}

/** Add buttons under a chart: zoom, for touch screens and anyone who can't pinch or scroll, and a table of its values. */
function addZoomButtons(canvas: HTMLCanvasElement) {
  const container = canvas.parentElement
  // Charts are rebuilt on the same canvas when their data changes. The buttons stay, so one in use keeps its focus.
  if (!container || container.querySelector('.chart-zoom')) return

  const group = document.createElement('div')
  group.className = 'chart-zoom'
  group.setAttribute('role', 'group')
  group.setAttribute('aria-label', 'Chart controls')
  const actions: [string, string, (chart: Chart) => void][] = [
    ['\u2212', 'Zoom out', chart => chart.zoom(1 / 1.5)],
    ['+', 'Zoom in', chart => chart.zoom(1.5)],
    ['Reset', 'Reset zoom', chart => chart.resetZoom()]
  ]
  for (const [text, label, action] of actions) {
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = text
    button.setAttribute('aria-label', label)
    button.addEventListener('click', () => {
      const chart = Chart.getChart(canvas)
      if (chart) action(chart)
    })
    group.append(button)
  }
  const table = document.createElement('button')
  table.type = 'button'
  table.className = 'chart-table-toggle'
  table.textContent = 'Show as table'
  table.addEventListener('click', () => {
    const chart = Chart.getChart(canvas)
    if (chart) table.textContent = toggleChartTable(chart) ? 'Show as chart' : 'Show as table'
  })
  group.append(table)
  container.append(group)
}

const resetZoomOnDoubleClick: Plugin = {
  id: 'resetZoomOnDoubleClick',
  afterInit(chart) {
    if (chart.options.plugins?.zoom?.pan?.enabled === false) return
    chart.canvas.title = chartZoomHint
    chart.canvas.tabIndex = 0
    chart.canvas.classList.add('is-zoomable')
    addZoomButtons(chart.canvas)
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === '+' || event.key === '=') chart.zoom(1.2)
      else if (event.key === '-') chart.zoom(1 / 1.2)
      else if (event.key === 'ArrowLeft') chart.pan({ x: 50, y: 0 })
      else if (event.key === 'ArrowRight') chart.pan({ x: -50, y: 0 })
      else if (event.key === 'Home') chart.resetZoom()
      else return
      event.preventDefault()
    }
    keyboardHandlers.set(chart, onKeyDown)
    chart.canvas.addEventListener('keydown', onKeyDown)
  },
  beforeUpdate(chart) {
    const ranges = savedZoomRanges.get(chart.canvas)
    if (!ranges) return

    Object.entries(ranges).forEach(([scaleId, range]) => {
      const options = chart.options.scales?.[scaleId] as ScaleRange | undefined
      if (!options) return
      options.min = range.min
      options.max = range.max
    })
    savedZoomRanges.delete(chart.canvas)
  },
  afterUpdate(chart) {
    refreshChartTable(chart)
  },
  beforeDestroy(chart) {
    const handler = keyboardHandlers.get(chart)
    if (handler) chart.canvas.removeEventListener('keydown', handler)
    keyboardHandlers.delete(chart)
    if (!chart.isZoomedOrPanned()) return

    const ranges = Object.fromEntries(
      Object.entries(chart.scales)
        .filter(([, scale]) => scale.isHorizontal())
        .map(([scaleId, scale]) => {
          const options = scale.options as ScaleRange
          return [scaleId, { min: options.min, max: options.max }]
        })
    )
    savedZoomRanges.set(chart.canvas, ranges)
  },
  afterEvent(chart, args) {
    const event = args.event as ChartEvent & { native?: Event }
    if (event.native?.type !== 'dblclick' || resettingCharts.has(chart)) return

    resettingCharts.add(chart)
    chart.resetZoom()
    resettingCharts.delete(chart)
  }
}

Chart.register(zoomPlugin, resetZoomOnDoubleClick)

if (!Chart.defaults.events.includes('dblclick')) Chart.defaults.events.push('dblclick')

Chart.defaults.plugins.zoom = {
  limits: {
    x: {
      min: 'original',
      max: 'original'
    }
  },
  pan: {
    enabled: true,
    mode: 'x',
    threshold: 10
  },
  zoom: {
    wheel: {
      enabled: true,
      speed: 0.1,
      // A plain wheel scrolls the page. Pinching a trackpad also counts as Ctrl.
      modifierKey: 'ctrl'
    },
    drag: {
      enabled: false
    },
    pinch: {
      enabled: true
    },
    mode: 'x'
  }
}
