export type LibraryMediaType = 'image' | 'video'
export type LibraryFilter = 'all' | LibraryMediaType

export interface LibraryItem {
  id: number
  filename: string
  media_type: LibraryMediaType
  exif_datetime: number | null
  width: number | null
  height: number | null
  duration: number | null
  file_size: number | null
}

export interface LibraryItemsPage {
  items: LibraryItem[]
  total: number
  photo_count: number
  video_count: number
}

export interface LibraryItemDetail extends LibraryItem {
  filepath: string
  last_modified: number | null
  make: string | null
  model: string | null
  lens: string | null
  f_number: number | null
  exposure_time: string | null
  iso: number | null
  focal_length: string | null
  location: string | null
  title: string | null
  caption: string | null
  tags: string | null
  codec: string | null
  framerate: number | null
  displayed_count: number
  last_displayed: number | null
}

export interface BinItem {
  name: string
  original_path: string | null
  media_type: LibraryMediaType | null
  file_size: number
  deleted_at: number
  expires_at: number | null
}

const SECONDS_PER_DAY = 86400

/** Append a newly loaded page, dropping anything already shown (the list can
 * shift by a row between requests when files arrive or are deleted). */
export function mergeLibraryPage(existing: LibraryItem[], page: LibraryItem[]): LibraryItem[] {
  const seen = new Set(existing.map(item => item.id))
  return [...existing, ...page.filter(item => !seen.has(item.id))]
}

/** Return a new set with `id` added or removed. */
export function toggleSelected<T>(selected: ReadonlySet<T>, id: T): Set<T> {
  const next = new Set(selected)
  if (next.has(id)) {
    next.delete(id)
  } else {
    next.add(id)
  }
  return next
}

/** Video length as m:ss, or h:mm:ss for an hour or more. */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return ''
  const total = Math.round(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = String(total % 60).padStart(2, '0')
  if (hours > 0) return `${hours}:${String(minutes).padStart(2, '0')}:${secs}`
  return `${minutes}:${secs}`
}

/** File size in the largest unit that keeps the number readable. */
export function formatFileSize(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`
}

/** Whole days until a bin item is removed for good, never below zero. */
export function daysUntil(timestamp: number | null, nowSeconds: number): number | null {
  if (timestamp == null) return null
  return Math.max(0, Math.ceil((timestamp - nowSeconds) / SECONDS_PER_DAY))
}

/** The folder part of a path relative to the pictures folder, for display. */
export function folderOf(path: string | null | undefined): string {
  if (!path) return ''
  const slash = path.lastIndexOf('/')
  return slash > 0 ? path.slice(0, slash) : ''
}
