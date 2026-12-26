/** Largest file the Browse page previews inline (1024-based, like the file list); bigger files are offered as a download. */
export const PREVIEW_MAX_BYTES = 1024 * 1024

/** Why a file of this size can't be previewed, or null when it can. */
export function previewBlockedBySize(size: number | undefined): string | null {
  return size !== undefined && size > PREVIEW_MAX_BYTES
    ? `This file is ${(size / PREVIEW_MAX_BYTES).toFixed(1)} MB, too large to preview.`
    : null
}

/** Why fetched bytes can't be shown, or null when they can: the file may have grown since the listing, or be binary. */
export function previewBlockedByContent(bytes: Uint8Array): string | null {
  return previewBlockedBySize(bytes.byteLength) ?? (bytes.includes(0) ? 'This looks like a binary file, so it can’t be previewed.' : null)
}

/** Replace one folder's entries with a fresh listing, dropping what was deleted from it and anything inside a deleted folder. */
export function mergeListing<T extends { path: string }>(current: T[], folder: string, listing: T[]): T[] {
  const prefix = `/${folder.replace(/^\/|\/$/g, '')}/`.replace('//', '/')
  const listed = new Set(listing.map((file) => file.path))
  const kept = current.filter(({ path }) => {
    if (listed.has(path)) return false
    if (!path.startsWith(prefix)) return true
    const child = prefix + path.slice(prefix.length).split('/')[0]
    return listed.has(child)
  })
  return [...kept, ...listing]
}
