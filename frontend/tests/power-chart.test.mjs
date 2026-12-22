import assert from 'node:assert/strict'
import fs from 'node:fs'
import { createRequire } from 'node:module'
import { test } from 'node:test'
import vm from 'node:vm'
import { LineElement } from 'chart.js'
import ts from 'typescript'

const require = createRequire(import.meta.url)

// Capture the options PowerChart passes to Chart.js without mounting a canvas.
function powerDatasets() {
  const source = fs.readFileSync(new URL('../src/components/PowerChart.tsx', import.meta.url), 'utf8')
  const module = { exports: {} }
  let datasets
  class Chart {
    static register() {}
    constructor(canvas, config) { datasets = config.data.datasets }
  }
  vm.runInNewContext(ts.transpileModule(source, {
    compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2023 }
  }).outputText, {
    module, exports: module.exports,
    document: { documentElement: {} },
    getComputedStyle: () => ({ getPropertyValue: () => '' }),
    MutationObserver: class { observe() {} },
    require(name) {
      if (name === 'react') return {
        useEffect: fn => fn(), useMemo: fn => fn(), useRef: () => ({ current: {} }), useState: value => [value]
      }
      if (name === 'chart.js') return { Chart }
      if (name.endsWith('/useStoredState')) return { useStoredState: () => [24] }
      if (name.endsWith('/useThemeRevision')) return { useThemeRevision: () => 0 }
      if (name.endsWith('/batteryChart')) return { formatPlanAction: () => '', pointsInWindow: () => [], toChartPoints: () => [] }
      if (name.endsWith('/powerChart')) return {
        cumulativeEnergyToPower: () => [], getPowerChartWindow: () => ({}), gridPowerPeaks: () => ({ import: 0, export: 0 })
      }
      if (name.endsWith('.css') || name.endsWith('/chartZoom')) return {}
      return require(name)
    }
  })
  module.exports.default({ data: { generated_at: '2026-12-19T00:00:00Z', series: {} }, plan: { rows: [] } })
  return datasets
}

test('power curves do not turn backwards or overshoot a long plateau after a steep rise', () => {
  const datasets = powerDatasets()
  assert.ok(datasets.length)
  for (const dataset of datasets) {
    // Pixel coordinates: a 5-minute rise followed by three hours at constant power.
    const line = new LineElement({
      options: { ...LineElement.defaults, ...dataset },
      points: [{ x: 5, y: 300 }, { x: 10, y: 20 }, { x: 190, y: 20 }]
    })
    line.updateControlPoints({ left: 0, right: 200, top: 0, bottom: 400 }, 'x')
    const { x } = line.interpolate({ y: 160 }, 'y')
    assert.ok(x >= 5 && x <= 10, `${dataset.label} rise left its time interval at x=${x}`)
    assert.equal(line.interpolate({ x: 100 }, 'x').y, 20, `${dataset.label} plateau should stay flat`)
  }
})
