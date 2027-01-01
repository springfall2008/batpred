import tree from '../assets/house/christmas-tree.webp'
import wreath from '../assets/house/christmas-wreath.webp'
import { lightsAlong } from '../utils/decorations'
import './ChristmasDecorations.css'

// All in the built-in art's 1500 x 1200 coordinates, which every variation of it shares
const ROOF_EDGES = [
  [{ x: 436, y: 376 }, { x: 531, y: 327 }, { x: 627, y: 480 }, { x: 706, y: 437 }, { x: 936, y: 563 }, { x: 1150, y: 331 }],
  [{ x: 664, y: 612 }, { x: 755, y: 663 }, { x: 797, y: 611 }]
]
// Window frames, clockwise from the top left
const WINDOWS = [
  [{ x: 485, y: 427 }, { x: 591, y: 486 }, { x: 591, y: 551 }, { x: 485, y: 494 }],
  [{ x: 485, y: 567 }, { x: 591, y: 626 }, { x: 591, y: 698 }, { x: 485, y: 640 }],
  [{ x: 732, y: 478 }, { x: 783, y: 506 }, { x: 783, y: 570 }, { x: 732, y: 543 }],
  [{ x: 816, y: 525 }, { x: 913, y: 581 }, { x: 913, y: 646 }, { x: 816, y: 593 }],
  [{ x: 1042, y: 549 }, { x: 1064, y: 537 }, { x: 1064, y: 579 }, { x: 1042, y: 593 }]
]
const TREE_LIGHTS = [[399, 652], [385, 664], [408, 674], [376, 686], [394, 692], [414, 699], [369, 712], [388, 716], [404, 723], [424, 728], [364, 738], [381, 744], [399, 749], [417, 753], [431, 751]].map(([x, y]) => ({ x, y }))
const COLOURS = ['red', 'gold', 'green', 'blue'] as const
const BULBS = [
  ...[...ROOF_EDGES.flatMap((edge) => lightsAlong(edge, 25)), ...TREE_LIGHTS].map((point) => ({ ...point, radius: 4.2 })),
  // Smaller and closer together; the loop's last bulb would sit on its first
  ...WINDOWS.flatMap((frame) => lightsAlong([...frame, frame[0]], 13).slice(0, -1)).map((point) => ({ ...point, radius: 2.8 }))
]

/** Fairy lights, tree and wreath over the built-in house; a custom picture has its roof and lawn elsewhere, so it gets none. */
export default function ChristmasDecorations({ night }: { night: boolean }) {
  return (
    <svg className={`overview-christmas ${night ? 'is-night' : ''}`} viewBox="0 0 1500 1200" preserveAspectRatio="none" aria-hidden="true">
      <defs>
        {COLOURS.map((colour) => (
          <radialGradient id={`overview-christmas-${colour}`} className={`is-${colour}`} key={colour}>
            <stop offset="0.2" stopColor="currentColor" stopOpacity="0.75" />
            <stop offset="1" stopColor="currentColor" stopOpacity="0" />
          </radialGradient>
        ))}
      </defs>
      <image className="overview-christmas-art" href={tree} x="320" y="598" width="150" height="200" />
      {/* On the garage, as the Home and EV connectors end on the front door; skewed to lie flat on it */}
      <image className="overview-christmas-art" href={wreath} x="-25" y="-25" width="50" height="50" transform="translate(864 722) skewY(29) scale(0.88 1)" />
      {ROOF_EDGES.map((edge, index) => <polyline className="overview-christmas-wire" points={edge.map(({ x, y }) => `${x},${y}`).join(' ')} key={index} />)}
      {WINDOWS.map((frame, index) => <polygon className="overview-christmas-wire" points={frame.map(({ x, y }) => `${x},${y}`).join(' ')} key={index} />)}
      {COLOURS.map((colour, group) => (
        <g className={`overview-christmas-lights is-${colour}`} key={colour}>
          {BULBS.filter((_, index) => index % COLOURS.length === group).map(({ x, y, radius }) => (
            <g key={`${x},${y}`}>
              <circle className="overview-christmas-glow" cx={x} cy={y} r={radius * 3.6} fill={`url(#overview-christmas-${colour})`} />
              <circle cx={x} cy={y} r={radius} />
            </g>
          ))}
        </g>
      ))}
    </svg>
  )
}
