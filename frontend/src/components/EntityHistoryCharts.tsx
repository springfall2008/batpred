import { useEffect, useRef } from 'react'
import { BarController, BarElement, CategoryScale, Chart, LinearScale, LineController, LineElement, PointElement, Tooltip, type ChartConfiguration, type Plugin } from 'chart.js'

import { useThemeRevision } from '../hooks/useThemeRevision'
import { roundTimeTicks } from '../utils/chartTicks'
import { formatChartTimestamp } from '../utils/chartZoom'
import { formatDuration, type EntityHistoryData, type HistoryLine, type HistoryTimeline } from '../utils/entityHistory'

import './BatteryChart.css'

Chart.register(BarController, BarElement, CategoryScale, LineController, LineElement, PointElement, LinearScale, Tooltip)

const lineColours = ['#2563eb', '#d97706', '#059669', '#db2777', '#7c3aed', '#0891b2', '#dc2626', '#65a30d']
/** The colour of a line. They repeat after the eighth. */
const lineColour = (index: number) => lineColours[index % lineColours.length]

/** The most states to list in a timeline's colour key. An entity whose text is always different has too many to help. */
const MAX_KEY_STATES = 12

type HistoryRange = Pick<EntityHistoryData, 'start' | 'end' | 'timezone'>
type TimelineBar = { x: [number, number], y: string, state: string, colour: string }

const formatTime = (value: unknown, timezone: string) => formatChartTimestamp(value, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }, timezone)

/** The time axis both kinds of chart share. */
function timeAxis({ start, end, timezone }: HistoryRange, text: string, grid: string) {
  return {
    type: 'linear' as const,
    afterBuildTicks: roundTimeTicks(timezone),
    min: start,
    max: end,
    grid: { color: grid },
    ticks: {
      color: text,
      maxTicksLimit: 9,
      maxRotation: 0,
      autoSkipPadding: 12,
      // Midnight is just the day, which keeps a week's labels apart on a phone
      callback: (value: string | number) => formatChartTimestamp(value, { weekday: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }, timezone).replace(', 00:00', '')
    }
  }
}

function themeColours() {
  const styles = getComputedStyle(document.documentElement)
  return {
    text: styles.getPropertyValue('--color-text-secondary').trim() || '#4b5563',
    grid: styles.getPropertyValue('--color-border').trim() || '#e5e7eb'
  }
}

/** Write each state on its bar where it fits. The outline keeps it readable on any colour of bar. */
const stateLabels: Plugin<'bar'> = {
  id: 'predbat-state-labels',
  afterDatasetsDraw(chart) {
    const { ctx, chartArea, data } = chart
    ctx.save()
    ctx.font = '600 11px sans-serif'
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    ctx.lineJoin = 'round'
    ctx.lineWidth = 3
    ctx.strokeStyle = 'rgba(0, 0, 0, 0.65)'
    ctx.fillStyle = '#fff'
    chart.getDatasetMeta(0).data.forEach((element, index) => {
      const { x, y, base } = element.getProps(['x', 'y', 'base'], true) as unknown as { x: number, y: number, base: number }
      const left = Math.max(Math.min(x, base), chartArea.left)
      const right = Math.min(Math.max(x, base), chartArea.right)
      const { state } = data.datasets[0].data[index] as unknown as TimelineBar
      if (right - left < 12 || ctx.measureText(state).width + 8 > right - left) return
      ctx.strokeText(state, (left + right) / 2, y)
      ctx.fillText(state, (left + right) / 2, y)
    })
    ctx.restore()
  }
}

function ColourKey({ label, items, line }: { label: string, items: Array<[name: string, colour: string]>, line?: boolean }) {
  return (
    <div className="battery-chart-legend" role="group" aria-label={label}>
      {items.map(([name, colour]) => (
        <span className={`battery-chart-legend-item ${line ? 'is-line' : ''}`} key={name}>
          <span className="battery-chart-legend-marker" style={{ '--battery-chart-legend-colour': colour } as React.CSSProperties} aria-hidden="true" />{name}
        </span>
      ))}
    </div>
  )
}

/** Draw a chart on a canvas, again whenever its configuration or the theme changes. */
function useChart(create: () => ChartConfiguration<'line'> | ChartConfiguration<'bar'>, dependencies: unknown[]) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const themeRevision = useThemeRevision()
  useEffect(() => {
    if (!canvasRef.current) return
    const chart = new Chart(canvasRef.current, create() as ChartConfiguration)
    return () => chart.destroy()
    // oxlint-disable-next-line react/exhaustive-deps -- create is a new function each time; the caller names what it reads
  }, [...dependencies, themeRevision])
  return canvasRef
}

/** Numbers with the same unit, each held until it next changes. */
export function HistoryLineChart({ lines, unit, range }: { lines: HistoryLine[], unit: string, range: HistoryRange }) {
  const canvasRef = useChart(() => {
    const { text, grid } = themeColours()
    return {
      type: 'line',
      data: {
        datasets: lines.map(({ name, points }, index) => ({
          label: name,
          data: points.map(([x, y]) => ({ x, y })),
          borderColor: lineColour(index),
          backgroundColor: lineColour(index),
          borderWidth: 2,
          pointRadius: 0,
          stepped: true
        }))
      },
      options: {
        animation: false, responsive: true, maintainAspectRatio: false, parsing: false, normalized: true,
        interaction: { intersect: false, mode: 'nearest', axis: 'x' },
        scales: {
          x: timeAxis(range, text, grid),
          y: { grid: { color: grid }, ticks: { color: text }, title: { display: Boolean(unit), text: unit, color: text } }
        },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: (items) => formatTime(items[0]?.parsed.x, range.timezone),
            label: (item) => `${item.dataset.label}: ${item.parsed.y}${unit ? ` ${unit}` : ''}`
          } }
        }
      }
    }
  }, [lines, unit, range])

  return <>
    {lines.length > 1 && <ColourKey label="Chart series" items={lines.map(({ name }, index) => [name, lineColour(index)])} line />}
    <div className="entity-history-canvas"><canvas ref={canvasRef} role="img" aria-label={`History of ${lines.map(({ name }) => name).join(', ')}`} /></div>
  </>
}

/** States over time, a row of coloured bars for each entity. */
export function HistoryTimelineChart({ timelines, range }: { timelines: HistoryTimeline[], range: HistoryRange }) {
  const canvasRef = useChart(() => {
    const { text, grid } = themeColours()
    const bars: TimelineBar[] = timelines.flatMap(({ name, ranges, colours }) => ranges.map(([start, end, state]) => ({ x: [start, end] as [number, number], y: name, state, colour: colours[state] })))
    return {
      type: 'bar',
      data: {
        labels: timelines.map(({ name }) => name),
        datasets: [{ data: bars as unknown as number[], backgroundColor: bars.map(({ colour }) => colour), grouped: false, borderSkipped: false, barPercentage: 0.8, categoryPercentage: 0.9 }]
      },
      plugins: [stateLabels],
      options: {
        indexAxis: 'y', animation: false, responsive: true, maintainAspectRatio: false,
        interaction: { intersect: true, mode: 'nearest' },
        scales: {
          x: timeAxis(range, text, grid),
          // One row needs no name beside it: it is in the heading
          y: { type: 'category', display: timelines.length > 1, grid: { display: false }, ticks: { color: text } }
        },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: {
            title: (items) => (items[0]?.raw as TimelineBar | undefined)?.y ?? '',
            label: (item) => {
              const { state, x: [start, end] } = item.raw as TimelineBar
              return [state, `${formatTime(start, range.timezone)} to ${formatTime(end, range.timezone)}`, formatDuration(end - start)]
            }
          } }
        }
      }
    }
  }, [timelines, range])

  const states = Object.entries<string>(Object.assign({}, ...timelines.map(({ colours }) => colours)))
  return <>
    {states.length <= MAX_KEY_STATES && <ColourKey label="States" items={states} />}
    <div className="entity-history-canvas is-timeline" style={{ height: `${timelines.length * 44 + 40}px` }}>
      <canvas ref={canvasRef} role="img" aria-label={`States of ${timelines.map(({ name }) => name).join(', ')}`} />
    </div>
  </>
}
