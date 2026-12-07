import { describe, expect, it } from 'vitest'
import {
  daysUntil,
  folderOf,
  formatDuration,
  formatFileSize,
  mergeLibraryPage,
  toggleSelected,
  type LibraryItem
} from './library'

function item(id: number): LibraryItem {
  return {
    id,
    filename: `${id}.jpg`,
    media_type: 'image',
    exif_datetime: null,
    width: null,
    height: null,
    duration: null,
    file_size: null
  }
}

describe('mergeLibraryPage', () => {
  it('appends new items and skips ones already shown', () => {
    const merged = mergeLibraryPage([item(1), item(2)], [item(2), item(3)])
    expect(merged.map(i => i.id)).toEqual([1, 2, 3])
  })
})

describe('toggleSelected', () => {
  it('adds and removes without changing the original set', () => {
    const start = new Set([1])
    const added = toggleSelected(start, 2)
    const removed = toggleSelected(added, 1)
    expect([...start]).toEqual([1])
    expect([...added].sort()).toEqual([1, 2])
    expect([...removed]).toEqual([2])
  })
})

describe('formatDuration', () => {
  it('formats minutes and hours', () => {
    expect(formatDuration(5)).toBe('0:05')
    expect(formatDuration(65.4)).toBe('1:05')
    expect(formatDuration(3725)).toBe('1:02:05')
  })

  it('returns nothing for missing or bad values', () => {
    expect(formatDuration(null)).toBe('')
    expect(formatDuration(-1)).toBe('')
    expect(formatDuration(Number.NaN)).toBe('')
  })
})

describe('formatFileSize', () => {
  it('picks a readable unit', () => {
    expect(formatFileSize(512)).toBe('512 B')
    expect(formatFileSize(1536)).toBe('1.5 KB')
    expect(formatFileSize(25 * 1024 * 1024)).toBe('25 MB')
    expect(formatFileSize(3 * 1024 ** 3)).toBe('3.0 GB')
  })

  it('returns nothing for missing values', () => {
    expect(formatFileSize(null)).toBe('')
  })
})

describe('daysUntil', () => {
  it('rounds up to whole days and stops at zero', () => {
    expect(daysUntil(1000 + 86400 * 2.5, 1000)).toBe(3)
    expect(daysUntil(500, 1000)).toBe(0)
    expect(daysUntil(null, 1000)).toBeNull()
  })
})

describe('folderOf', () => {
  it('drops the file name', () => {
    expect(folderOf('/home/pi/Pictures/uploads/a.jpg')).toBe('/home/pi/Pictures/uploads')
    expect(folderOf('a.jpg')).toBe('')
    expect(folderOf(null)).toBe('')
  })
})
