import type { Chart, TooltipItem } from 'chart.js'

const shownFor = new WeakMap<Element, string>()

/** What a chart's tooltips say for every point, as a table: one row for each time and one column for each line. */
export function chartTable(chart: Chart): { headings: string[], rows: string[][] } {
  const callbacks = chart.options.plugins?.tooltip?.callbacks
  const columns: string[] = []
  const held = new Set<string>()
  const gaps = new Map<string, number[]>()
  const rows: { key: number, cells: string[] }[] = []
  const byKey = new Map<number, string[][]>()
  const sideways = chart.options.indexAxis === 'y'

  chart.data.datasets.forEach((dataset, datasetIndex) => {
    if (!chart.isDatasetVisible(datasetIndex)) return
    // Chart.js builds its own tooltips from these two, but its types keep them private
    const controller = chart.getDatasetMeta(datasetIndex).controller as unknown as { getLabelAndValue(index: number): { label: string, value: string }, getParsed(index: number): object }
    const name = dataset.label ?? 'Value'
    dataset.data.forEach((raw, dataIndex) => {
      const { label, value } = controller.getLabelAndValue(dataIndex)
      const item = { chart, dataset, datasetIndex, dataIndex, raw, label, formattedValue: value, parsed: controller.getParsed(dataIndex) } as unknown as TooltipItem<'line'>
      if (!sideways && !Number.isFinite(item.parsed.y)) {
        if (!('spanGaps' in dataset && dataset.spanGaps)) gaps.set(name, [...(gaps.get(name) ?? []), item.parsed.x ?? dataIndex])
        return
      }
      const says = (callback: unknown, argument: unknown) => typeof callback === 'function' ? [callback.call(chart.tooltip, argument)].flat().filter(Boolean).join(', ') : ''
      const text = says(callbacks?.label, item)
      if (!text) return
      if (!columns.includes(name)) columns.push(name)
      if ('stepped' in dataset && dataset.stepped) held.add(name)
      const column = columns.indexOf(name) + 1
      const key = sideways ? dataIndex : item.parsed.x ?? dataIndex
      const cell = text.startsWith(`${name}: `) ? text.slice(name.length + 2) : text
      const sameTime = byKey.get(key) ?? []
      if (sameTime.some((candidate) => candidate[column] === cell)) return
      let cells = sameTime.find((candidate) => candidate[column] === undefined)
      if (!cells) {
        cells = [says(callbacks?.title, [item])]
        rows.push({ key, cells })
        byKey.set(key, [...sameTime, cells])
      }
      cells[column] = cell
    })
  })
  rows.sort((left, right) => left.key - right.key)
  // A stepped line holds each value until the next. Any other line's steady stretch is sent as its two ends only, so it has that value between them. Neither goes past a gap
  if (!sideways) columns.forEach((name, index) => {
    let last = -1
    rows.forEach(({ cells }, row) => {
      const text = cells[index + 1]
      if (text === undefined) return
      const before = rows[last]
      if (before && (before.cells[index + 1] === text || held.has(name))) {
        const gap = gaps.get(name)?.find((key) => key > before.key) ?? Infinity
        for (let between = last + 1; between < row && rows[between].key < gap; between += 1) rows[between].cells[index + 1] = before.cells[index + 1]
      }
      last = row
    })
  })
  return {
    headings: [sideways ? 'Name' : 'When', ...columns],
    rows: rows.map(({ cells }) => Array.from({ length: columns.length + 1 }, (_, index) => cells[index] ?? '—'))
  }
}

function fill(wrap: HTMLElement, chart: Chart) {
  const { headings, rows } = chartTable(chart)
  wrap.setAttribute('aria-label', `${chart.canvas.getAttribute('aria-label') ?? 'Chart'}, as a table`)
  const table = document.createElement('table')
  const addRow = (section: HTMLTableSectionElement, cells: string[], heading: boolean) => {
    const row = section.insertRow()
    cells.forEach((text, index) => {
      const cell = document.createElement(heading || index === 0 ? 'th' : 'td')
      if (cell.tagName === 'TH') cell.setAttribute('scope', heading ? 'col' : 'row')
      cell.textContent = text
      row.append(cell)
    })
  }
  addRow(table.createTHead(), headings, true)
  const body = table.createTBody()
  rows.forEach((cells) => addRow(body, cells, false))
  const { scrollTop, scrollLeft } = wrap
  wrap.replaceChildren(table)
  wrap.scrollTop = scrollTop
  wrap.scrollLeft = scrollLeft
  shownFor.set(wrap, chart.id)
}

/** Swap a chart for its table, or back. Returns whether the table is now shown. */
export function toggleChartTable(chart: Chart): boolean {
  const container = chart.canvas.parentElement
  const open = container?.querySelector('.chart-table')
  if (open || !container) {
    open?.remove()
    return false
  }
  const wrap = document.createElement('div')
  wrap.className = 'chart-table'
  wrap.tabIndex = 0
  wrap.setAttribute('role', 'region')
  fill(wrap, chart)
  container.append(wrap)
  return true
}

/** A chart is made again when its data changes, so bring a table that is open up to date with it. */
export function refreshChartTable(chart: Chart) {
  const wrap = chart.canvas.parentElement?.querySelector<HTMLElement>('.chart-table')
  if (wrap && shownFor.get(wrap) !== chart.id) fill(wrap, chart)
}
