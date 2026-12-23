import { useEffect, useRef } from 'react'
import { rainSpread } from '../utils/overview'

// The referenced CodePen's spreads (opacity 1-90%, 0.15-2.25s per fall), at half its drop size
const DROPS = Array.from({ length: 500 }, (_, index) => {
  const step = (salt: number, steps: number) => 1 + Math.floor(rainSpread(index, salt) * steps)
  return { left: step(2, 1200) / 1000 - 0.1, opacity: step(3, 90) / 100, length: step(4, 80) / 20, seconds: step(1, 15) * 0.15, offset: step(5, 25) * 0.5 }
})

/** Streaks that fall along `angle` (90 is straight down), each with its own length, speed and opacity. One canvas, as an animated element per drop kept the CPU busy. */
export default function RainCanvas({ angle, speed }: { angle: number; speed: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const canvas = canvasRef.current
    const context = canvas?.getContext('2d')
    if (!canvas || !context) return
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')
    // Fewer drops on small or slow screens
    const fewerDrops = window.matchMedia('(max-width: 900px), (update: slow)')
    const style = getComputedStyle(canvas)
    const cos = Math.cos(angle * Math.PI / 180)
    const sin = Math.sin(angle * Math.PI / 180)
    let width = 0, height = 0, vmin = 0, scale = 1, frame = 0

    function draw(now: number) {
      if (!canvas || !context) return
      const [pixelWidth, pixelHeight] = [Math.round(width * scale), Math.round(height * scale)]
      // Resizing wipes the canvas, so do it just before drawing; in the observer it would blank the frame just drawn
      if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) Object.assign(canvas, { width: pixelWidth, height: pixelHeight })
      context.setTransform(1, 0, 0, 1, 0, 0)
      context.clearRect(0, 0, canvas.width, canvas.height)
      // Read on every frame, as the theme or nightfall can change it
      context.fillStyle = style.color
      const thickness = 0.125 * vmin
      for (const drop of fewerDrops.matches ? DROPS.slice(0, 200) : DROPS) {
        const progress = (now / 1000 * speed + drop.offset * speed) % drop.seconds / drop.seconds
        // Speeds up as it falls, close to CSS ease-in
        const fallen = progress ** (5 / 3) * (1.15 * height + 10 * vmin)
        const length = drop.length * vmin
        const x = drop.left * width + length / 2 + fallen * cos
        const y = -5 * vmin + fallen * sin
        context.setTransform(scale * cos, scale * sin, -scale * sin, scale * cos, scale * x, scale * y)
        context.globalAlpha = drop.opacity
        // A wedge, thickest at the front
        context.beginPath()
        context.moveTo(-length / 2, thickness / 2)
        context.lineTo(length / 2, -thickness / 2)
        context.lineTo(length / 2, thickness / 2)
        context.fill()
      }
      frame = requestAnimationFrame(draw)
    }

    function start() {
      cancelAnimationFrame(frame)
      if (!reducedMotion.matches) frame = requestAnimationFrame(draw)
    }

    const observer = new ResizeObserver(([entry]) => {
      ({ width, height } = entry.contentRect)
      vmin = Math.min(window.innerWidth, window.innerHeight) / 100
      scale = window.devicePixelRatio || 1
    })
    observer.observe(canvas)
    reducedMotion.addEventListener('change', start)
    start()

    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      reducedMotion.removeEventListener('change', start)
    }
  }, [angle, speed])

  return <canvas ref={canvasRef} className="overview-rain" />
}
