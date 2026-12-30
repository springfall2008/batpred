import assert from 'node:assert/strict'
import { test } from 'node:test'

import { fakeHooks, loadTs, nodes, text } from './load-ts.mjs'

const { slotLines, dayLines, dayNumber, dayTimestamp, minuteLabel } = loadTs(new URL('../src/utils/pvCalibration.ts', import.meta.url))
const slots = { points: [[720, 0.8, 2, 1], [720, 4.5, 1, 0.01]], raw_adj: { 720: 0.7, 690: 0.75, 0: 0.72 }, adj: { 720: 0.8, 690: 0.82, 0: 0.81 }, evidence_minutes: [690, 720] }
const days = { points: [['2026-12-01', 0.8, 10, false], ['2026-12-02', 0.02, 8, true], ['2026-12-03', null, 0, false], ['2026-12-04', 0.9, 5, false]], raw_total: 0.79, total: 0.83 }
const data = {
  chart: 'pv_calibration', ready: true, state: 'On', rows: [['Calibration', 'On'], ['Reason', ''], ['Day factor applied', '0.83']],
  description: 'How it works.', message: null, slots, days, bands: [{ time: '12:00-14:00', forecast_kwh: 2.5, actual_kwh: 2, unshrunk: 0.79, applied: 0.83, points: 12 }]
}

test('half hours are drawn up to a ratio of 3, larger for more energy and fainter when older', () => {
  const [dots, unshrunk, applied] = slotLines(slots)
  assert.deepEqual(Array.from(dots.points, ({ x, y, ratio }) => [x, y, ratio]), [[720, 0.8, 0.8], [720, 3, 4.5]])
  assert.deepEqual(Array.from(dots.radii), [8, 5.5])
  assert.deepEqual(Array.from(dots.strengths), [1, 0.2])
  // In time order, with a gap where a slot has no evidence of its own
  assert.deepEqual(Array.from(applied.points, ({ x, y }) => [x, y]), [[0, NaN], [690, 0.82], [720, 0.8]])
  assert.equal(unshrunk.points[2].y, 0.7)
})

test('down days are kept apart, and a day with no forecast is not drawn', () => {
  const [used, down, unshrunk, applied] = dayLines(days)
  assert.deepEqual(Array.from(used.points, point => point.x), [dayNumber('2026-12-01'), dayNumber('2026-12-04')])
  assert.deepEqual(Array.from(down.points, point => point.x), [dayNumber('2026-12-02')])
  assert.deepEqual(Array.from(applied.points, ({ x, y }) => [x, y]), [[dayNumber('2026-12-01'), 0.83], [dayNumber('2026-12-04'), 0.83]])
  assert.equal(unshrunk.points[0].y, 0.79)
  assert.equal(dayTimestamp(dayNumber('2026-12-04')), Date.parse('2026-12-04T00:00:00Z'))
  assert.equal(minuteLabel(750), '12:30')
})

/** Render the page and return its nodes, text and the charts it draws. */
function draw(props) {
  const hooks = fakeHooks()
  const charts = []
  class Chart {
    static register() {}
    constructor(_canvas, options) { charts.push(options) }
    destroy() {}
  }
  const { default: PvCalibrationChart } = loadTs(new URL('../src/components/PvCalibrationChart.tsx', import.meta.url), {
    mocks: {
      react: { ...hooks.react, useRef: () => ({ current: {} }) }, 'chart.js': { Chart }, '/useThemeRevision': { useThemeRevision: () => 0 },
      '/chartZoom': { formatChartTimestamp: (value, _options, timezone) => `${new Date(value).toISOString().slice(0, 10)} ${timezone}` }
    },
    document: {}, getComputedStyle: () => ({ getPropertyValue: () => '' })
  })
  hooks.begin()
  const page = PvCalibrationChart({ data: { ...data, ...props } })
  const evidence = nodes(page).filter(node => typeof node.type === 'function')
  const drawn = evidence.map(node => node.type(node.props))
  hooks.flush()
  return { text: text(page), nodes: [...nodes(page), ...drawn.flatMap(nodes)], legends: drawn.map(text), charts }
}

test('the page shows the status, both charts and the two-hour bands', () => {
  const page = draw({})
  assert.match(page.text, /Day factor applied\s*0\.83/)
  assert.doesNotMatch(page.text, /Reason/)
  assert.match(page.text, /12:00-14:00\s*2\.50\s*2\.00\s*0\.79\s*0\.83\s*12/)
  assert.match(page.legends[0], /Stored days.*Unshrunk.*Applied/)
  assert.match(page.legends[1], /Down days \(skipped\)/)
  assert.equal(page.nodes.filter(node => node.type === 'canvas' && node.props['aria-label']).length, 2)

  const [time, day] = page.charts.map(chart => chart.options)
  assert.deepEqual([time.scales.x.min, time.scales.x.max, time.scales.x.ticks.callback(120)], [0, 1440, '02:00'])
  assert.equal(day.scales.x.ticks.callback(dayNumber('2026-12-04')), '2026-12-04 UTC')
  // The axis runs half a day past each end, which is not a day to label
  assert.deepEqual([day.scales.x.min, day.scales.x.max, day.scales.x.ticks.includeBounds], [dayNumber('2026-12-01') - 0.5, dayNumber('2026-12-04') + 0.5, false])
  const dots = page.charts[0].data.datasets[0]
  // The real ratio, not the 3 it is drawn at
  assert.equal(time.plugins.tooltip.callbacks.label({ dataset: dots, raw: dots.data[1], parsed: { y: 3 } }), 'Stored days: 4.50 of the 1.00 kWh forecast')
  assert.equal(time.plugins.tooltip.callbacks.label({ dataset: { label: 'Applied' }, raw: { x: 720, y: 0.8 }, parsed: { y: 0.8 } }), 'Applied: 0.80')
})

test('with nothing to draw the page says why', () => {
  const none = { slots: null, days: null, bands: null }
  const waiting = draw({ ...none, state: 'Waiting', message: 'Not enough evidence to calibrate yet.' })
  assert.match(waiting.text, /Calibration/)
  assert.match(waiting.text, /Not enough evidence/)
  assert.equal(waiting.charts.length, 0)
  const stopped = draw({ ...none, state: null, rows: [], description: '', message: 'Solar forecast component is not running.' })
  assert.match(stopped.text, /not running/)
  assert.ok(!stopped.nodes.some(node => node.type === 'table'))
})
