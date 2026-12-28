import type { Chart, Plugin } from 'chart.js'

/** Draw a dashed line at a time on a line chart, labelled between the chart and its times so no data covers the label, unless zooming has moved that time out of view. */
export function drawTimeMarker({ ctx, chartArea, scales }: Chart<'line'>, timestamp: number, label: string, colour: string) {
  const x = scales.x.getPixelForValue(timestamp)
  if (x < chartArea.left || x > chartArea.right) return
  ctx.save()
  ctx.strokeStyle = colour
  ctx.lineWidth = 1.5
  ctx.setLineDash([5, 4])
  ctx.beginPath()
  ctx.moveTo(x, chartArea.top)
  ctx.lineTo(x, chartArea.bottom)
  ctx.stroke()
  ctx.setLineDash([])
  ctx.fillStyle = colour
  ctx.font = '600 11px sans-serif'
  ctx.textAlign = 'center'
  const half = ctx.measureText(label).width / 2
  ctx.fillText(label, Math.min(Math.max(x, chartArea.left + half), chartArea.right - half), chartArea.bottom + 13)
  ctx.restore()
}

/** Shade elapsed time and mark the current time on a line chart. */
export function chartNowMarker(id: string, now: number, colour: string): Plugin<'line'> {
  return {
    id,
    beforeInit(chart) {
      // Moves the times down to make room for the label
      chart.options.scales!.x!.ticks!.padding = 10
    },
    beforeDatasetsDraw({ ctx, chartArea, scales }) {
      const x = Math.min(Math.max(scales.x.getPixelForValue(now), chartArea.left), chartArea.right)
      ctx.save()
      ctx.fillStyle = 'rgba(15, 23, 42, 0.07)'
      ctx.fillRect(chartArea.left, chartArea.top, x - chartArea.left, chartArea.bottom - chartArea.top)
      ctx.restore()
    },
    afterDatasetsDraw(chart) {
      drawTimeMarker(chart, now, 'Now', colour)
    }
  }
}
