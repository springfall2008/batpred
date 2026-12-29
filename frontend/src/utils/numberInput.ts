/** Read a number box: null when it is blank or not a number, because Number('') is 0. */
export function parseNumberInput(text: string): number | null {
  const value = Number(text)
  return text.trim() !== '' && Number.isFinite(value) ? value : null
}
