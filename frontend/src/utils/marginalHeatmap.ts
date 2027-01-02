/** Lowest to highest, as on the classic page. Black text is readable on all of them. */
const colours = ['#00b050', '#85c21a', '#ffff00', '#ffa500', '#ff0000']

/** The colour for a rate, splitting the range into equal bands from green to red. */
export function heatColour(value: number, min: number, max: number): string {
  const band = max > min ? Math.floor((value - min) / (max - min) * colours.length) : 0
  return colours[Math.min(Math.max(band, 0), colours.length - 1)]
}
