/** Largest file the Browse page previews inline; bigger files are offered as a download. */
export const PREVIEW_MAX_BYTES = 1_000_000

/** Why a file can't be previewed before fetching it, or null when it can. */
export function previewBlockedBySize(size: number | undefined): string | null {
  return size !== undefined && size > PREVIEW_MAX_BYTES
    ? `This file is ${(size / 1_000_000).toFixed(1)} MB, too large to preview. Download it instead.`
    : null
}

/** Text to show for fetched content: binary files get a notice rather than garbage. */
export function previewText(text: string): string {
  return text.includes('\u0000') ? 'This looks like a binary file. Download it to open it.' : text
}
