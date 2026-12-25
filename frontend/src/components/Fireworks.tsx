import type { CSSProperties } from 'react'
import './Fireworks.css'

const COLOURS = { gold: '#ffd166', red: '#ff5c5c', green: '#6ee7a0', blue: '#7cb8ff', pink: '#ff8ad8' }
// Middle and width as a share of the scene, clear of the roof, and each one's turn in the show in seconds
const BURSTS: { left: number; top: number; width: number; colour: keyof typeof COLOURS; delay: number }[] = [
  { left: 16, top: 13, width: 25, colour: 'gold', delay: 0 },
  { left: 86, top: 9, width: 28, colour: 'red', delay: 1.7 },
  { left: 36, top: 2, width: 19, colour: 'blue', delay: 3.1 },
  { left: 71, top: 1, width: 20, colour: 'green', delay: 4.4 },
  { left: 6, top: 27, width: 18, colour: 'pink', delay: 5.6 },
  { left: 95, top: 27, width: 17, colour: 'gold', delay: 6.8 }
]

/** One spark's trail, from near the middle outwards and drooping as it falls. */
function trail(angle: number, reach: number): string {
  const [x, y] = [Math.cos(angle) * reach, Math.sin(angle) * reach]
  return `M ${(x * 0.25).toFixed(1)} ${(y * 0.25).toFixed(1)} Q ${(x * 0.75).toFixed(1)} ${(y * 0.75).toFixed(1)} ${x.toFixed(1)} ${(y + reach * 0.14).toFixed(1)}`
}

// Two rings of sparks, the inner one set between the outer one's
const TRAILS = [{ count: 22, reach: 82 }, { count: 14, reach: 50 }].map(({ count, reach }) =>
  // Every third spark falls short, so the burst is not a perfect wheel
  Array.from({ length: count }, (_, index) => trail((index + 0.5) * 2 * Math.PI / count, reach * (index % 3 ? 1 : 0.86))).join(' ')
)

/** Fireworks in the sky behind the built-in house. */
export default function Fireworks() {
  return (
    <div className="overview-fireworks" aria-hidden="true">
      {BURSTS.map(({ left, top, width, colour, delay }, index) => (
        <span key={index} style={{ left: `${left}%`, top: `${top}%`, width: `${width}%`, '--firework-delay': `${delay}s` } as CSSProperties}>
          <svg viewBox="-100 -100 200 200">
            <defs>
              <radialGradient id={`overview-firework-${index}`} gradientUnits="userSpaceOnUse" cx="0" cy="0" r="92">
                <stop offset="0.1" stopColor={COLOURS[colour]} stopOpacity="0" />
                <stop offset="0.75" stopColor={COLOURS[colour]} />
                <stop offset="1" stopColor="#fffbe8" />
              </radialGradient>
            </defs>
            {TRAILS.map((path) => <path d={path} stroke={`url(#overview-firework-${index})`} key={path} />)}
          </svg>
        </span>
      ))}
    </div>
  )
}
