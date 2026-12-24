import type { Chart, Plugin } from 'chart.js'

/** Draw a labelled dashed line at a time on a line chart, unless zooming has moved that time out of view. */
export function drawTimeMarker({ ctx, chartArea, scales }: Chart<'line'>, timestamp: number, label: string, colour: string, alignRight = false) {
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
  ctx.textAlign = alignRight ? 'right' : 'left'
  ctx.fillText(label, x + (alignRight ? -5 : 5), chartArea.top + 13)
  ctx.restore()
}

/** Shade elapsed time and mark the current time on a line chart. */
export function chartNowMarker(id: string, now: number, colour: string): Plugin<'line'> {
  return {
    id,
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
