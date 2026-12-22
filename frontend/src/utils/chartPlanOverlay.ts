import type { Plugin } from 'chart.js'

import type { Plan } from '../types/plan'
import { chartNowMarker, drawTimeMarker } from './chartNowMarker'

type PlanOverlayOptions = {
  start: number
  end: number
  now: number
  nowColour: string
  /** Draws a line at zero, for charts whose values can be negative. */
  zeroColour?: string
  predictionEnd?: number | null
}

/** Shade elapsed time and the plan's charge and export slots, and mark the current time, on a line chart. */
export function chartPlanOverlay(plan: Plan, { start, end, now, nowColour, zeroColour, predictionEnd = null }: PlanOverlayOptions): Plugin<'line'>[] {
  return [
    chartNowMarker('predbat-now-marker', now, nowColour),
    {
      id: 'predbat-plan-overlay',
      beforeDatasetsDraw({ ctx, chartArea, scales }) {
        ctx.save()
        plan.rows.forEach((row, index) => {
          const rowStart = Date.parse(row.time)
          const nextStart = plan.rows[index + 1] ? Date.parse(plan.rows[index + 1].time) : rowStart + 30 * 60 * 1000
          const bandStart = Math.max(rowStart, start)
          const bandEnd = Math.min(nextStart, end)
          const state = row.state.toLowerCase()

          if (bandEnd <= bandStart || (!state.includes('chrg') && !state.includes('charge') && !state.includes('exp'))) {
            return
          }

          ctx.fillStyle = state.includes('exp') ? 'rgba(124, 58, 237, 0.08)' : 'rgba(37, 99, 235, 0.08)'
          // A zoomed chart has slots outside its area, which must not be drawn over the axis
          const left = Math.max(scales.x.getPixelForValue(bandStart), chartArea.left)
          const right = Math.min(scales.x.getPixelForValue(bandEnd), chartArea.right)
          if (right > left) ctx.fillRect(left, chartArea.top, right - left, chartArea.bottom - chartArea.top)
        })
        ctx.restore()
      },
      afterDatasetsDraw(chart) {
        if (zeroColour) {
          const { ctx, chartArea, scales } = chart
          const zero = scales.y.getPixelForValue(0)
          if (zero >= chartArea.top && zero <= chartArea.bottom) {
            ctx.save()
            ctx.strokeStyle = zeroColour
            ctx.lineWidth = 1.5
            ctx.beginPath()
            ctx.moveTo(chartArea.left, zero)
            ctx.lineTo(chartArea.right, zero)
            ctx.stroke()
            ctx.restore()
          }
        }

        if (predictionEnd !== null && predictionEnd >= start && predictionEnd <= end) {
          drawTimeMarker(chart, predictionEnd, 'Prediction ends', '#64748b', true)
        }
      }
    }
  ]
}
