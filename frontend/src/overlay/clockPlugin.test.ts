import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Read from disk rather than a `?raw` import: the plugin lives outside the
// frontend root, which Vite's module loader refuses to serve. Built with
// node:path because happy-dom replaces the global URL class.
const clockHtml = readFileSync(
  resolve(
    dirname(fileURLToPath(import.meta.url)),
    '../../../src/picframe/overlay_plugins/clock/index.html'
  ),
  'utf8'
)

/**
 * The built-in clock plugin (src/picframe/overlay_plugins/clock/index.html) is a
 * self-contained page with an inline script. These tests load its markup and run
 * that script in happy-dom, then drive it with the same postMessage traffic the
 * overlay shell sends: `picframe:config` and `picframe:data`.
 */

const NOW = Date.UTC(2026, 11, 7, 20, 46, 30) // Monday 2026-12-07 20:46:30 UTC

const DATE_OPTIONS: Intl.DateTimeFormatOptions = {
  weekday: 'long',
  year: 'numeric',
  month: 'long',
  day: 'numeric'
}

let listeners: EventListener[] = []

function loadClock(): void {
  const doc = new DOMParser().parseFromString(clockHtml, 'text/html')
  const script = doc.querySelector('script')?.textContent ?? ''
  doc.querySelectorAll('script').forEach(s => s.remove())
  document.body.innerHTML = doc.body.innerHTML
  // Capture the plugin's message listener so each test can remove it again.
  const add = window.addEventListener.bind(window)
  const spy = vi
    .spyOn(window, 'addEventListener')
    .mockImplementation((type: string, listener: unknown, options?: unknown) => {
      if (type === 'message') listeners.push(listener as EventListener)
      add(type, listener as EventListener, options as AddEventListenerOptions)
    })
  new Function(script)()
  spy.mockRestore()
}

function post(data: Record<string, unknown>): void {
  window.dispatchEvent(new MessageEvent('message', { data }))
}

function text(id: string): string {
  return document.getElementById(id)?.textContent ?? ''
}

function utcDateText(epochMs: number): string {
  return new Date(epochMs).toLocaleDateString(undefined, { ...DATE_OPTIONS, timeZone: 'UTC' })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
  listeners = []
  loadClock()
})

afterEach(() => {
  listeners.forEach(l => window.removeEventListener('message', l))
  vi.clearAllTimers()
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('clock plugin - local UTC offset from the worker', () => {
  it('uses the browser local time until an offset arrives', () => {
    post({ type: 'picframe:config', config: { style: 'digital', show_date: true } })
    const local = new Date(NOW)
    const expected = `${local.getHours()}:${String(local.getMinutes()).padStart(2, '0')}`
    expect(text('time')).toBe(expected)
    expect(text('date')).toBe(local.toLocaleDateString(undefined, DATE_OPTIONS))
  })

  it('renders time and date from the pushed offset, not the browser zone', () => {
    post({ type: 'picframe:config', config: { style: 'digital', show_date: true } })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: -360 })
    expect(text('time')).toBe('14:46')
    expect(text('date')).toBe(utcDateText(Date.UTC(2026, 11, 7)))
  })

  it('moves the date when the offset crosses midnight', () => {
    post({ type: 'picframe:config', config: { style: 'digital', show_date: true } })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: 330 })
    expect(text('time')).toBe('2:16')
    expect(text('date')).toBe(utcDateText(Date.UTC(2026, 11, 8)))
  })

  it('keeps ticking on the offset', () => {
    post({
      type: 'picframe:config',
      config: { style: 'digital', show_seconds: true, show_date: false }
    })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: -360 })
    expect(text('time')).toBe('14:46:30')
    vi.advanceTimersByTime(31_000)
    expect(text('time')).toBe('14:47:01')
  })

  it('applies the offset to 12h format and custom strftime patterns', () => {
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: -360 })
    post({ type: 'picframe:config', config: { style: 'digital', clock_format: '12h' } })
    expect(text('time')).toBe('2:46 PM')
    post({
      type: 'picframe:config',
      config: { custom_format: '%A %a %Y-%m-%d %-I:%M %p %H %j %w' }
    })
    expect(text('time')).toBe('Monday Mon 2026-12-07 2:46 PM 14 341 1')
  })

  it('drives the analog hands from the offset', () => {
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: -360 })
    post({
      type: 'picframe:config',
      config: { style: 'analog', show_seconds: true, show_date: true }
    })
    // 14:46:30 -> hour hand (2 + 46/60) * 30, minute hand (46 + 30/60) * 6.
    expect(document.getElementById('hand-hour')?.getAttribute('transform')).toBe('rotate(83)')
    expect(document.getElementById('hand-minute')?.getAttribute('transform')).toBe('rotate(279)')
    expect(document.getElementById('hand-second')?.getAttribute('transform')).toBe('rotate(180)')
    expect(text('analog-date')).toBe(utcDateText(Date.UTC(2026, 11, 7)))
  })

  it('ignores offsets that are not numbers', () => {
    post({ type: 'picframe:config', config: { style: 'digital' } })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: -360 })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: null })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: 'abc' })
    post({ type: 'picframe:data', key: 'utc_offset_minutes', value: '' })
    expect(text('time')).toBe('14:46')
  })
})
