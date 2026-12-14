/** Largest file the Browse page previews inline (1024-based, like the file list); bigger files are offered as a download. */
export const PREVIEW_MAX_BYTES = 1024 * 1024

/** Why a file of this size can't be previewed, or null when it can. */
export function previewBlockedBySize(size: number | undefined): string | null {
  return size !== undefined && size > PREVIEW_MAX_BYTES
    ? `This file is ${(size / PREVIEW_MAX_BYTES).toFixed(1)} MB, too large to preview.`
    : null
}

/** Why fetched content can't be shown, or null when it can: it may have grown since the listing, or be binary. */
export function previewBlockedByContent(text: string): string | null {
  return previewBlockedBySize(new Blob([text]).size) ?? (text.includes('\u0000') ? 'This looks like a binary file, so it can’t be previewed.' : null)
}
