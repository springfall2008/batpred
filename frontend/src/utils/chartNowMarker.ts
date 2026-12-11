import type { Plugin } from 'chart.js'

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
    afterDatasetsDraw({ ctx, chartArea, scales }) {
      const x = scales.x.getPixelForValue(now)
      ctx.save()
      ctx.strokeStyle = colour
      ctx.setLineDash([5, 4])
      ctx.beginPath()
      ctx.moveTo(x, chartArea.top)
      ctx.lineTo(x, chartArea.bottom)
      ctx.stroke()
      ctx.setLineDash([])
      ctx.fillStyle = colour
      ctx.font = '600 11px sans-serif'
      ctx.fillText('Now', x + 5, chartArea.top + 13)
      ctx.restore()
    }
  }
}
