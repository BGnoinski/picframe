import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Read from disk rather than a `?raw` import: the plugin lives outside the
// frontend root, which Vite's module loader refuses to serve. Built with
// node:path because happy-dom replaces the global URL class.
const textHtml = readFileSync(
  resolve(
    dirname(fileURLToPath(import.meta.url)),
    '../../../src/picframe/overlay_plugins/text/index.html'
  ),
  'utf8'
)

/**
 * The built-in caption plugin (src/picframe/overlay_plugins/text/index.html) is a
 * self-contained page with an inline script. These tests load its markup and run
 * that script in happy-dom, then drive it with the postMessage traffic the
 * overlay shell sends: `picframe:config` and `picframe:media`.
 */

let listeners: EventListener[] = []

function loadPlugin(): void {
  const doc = new DOMParser().parseFromString(textHtml, 'text/html')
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

function caption(): string {
  return document.getElementById('caption')?.textContent ?? ''
}

function showFile(fileName: string, exif: Record<string, unknown> = {}): void {
  post({
    type: 'picframe:media',
    media: { file_path: `/home/picframe/Pictures/uploads/${fileName}`, exif }
  })
}

describe('caption plugin - who token', () => {
  beforeEach(() => {
    listeners = []
    loadPlugin()
  })

  afterEach(() => {
    listeners.forEach(l => window.removeEventListener('message', l))
    document.body.innerHTML = ''
  })

  it('shows the sender and not the file name by default', () => {
    showFile('Ben Gnoinski - IMG2096.jpeg')
    expect(caption()).toBe('Ben Gnoinski')
  })

  it('shows the sender and the date with the default format', () => {
    // 2024-03-09 12:00 local time, so the date does not depend on the zone.
    const when = new Date(2024, 2, 9, 12, 0, 0).getTime() / 1000
    showFile('Amanda Kerr - IMG2317.jpeg', { exif_datetime: when })
    expect(caption()).toBe('Amanda Kerr - Mar 09, 2024')
  })

  it('takes only the part before the first separator', () => {
    showFile('Joanne McCreary - trip - day 2.jpg')
    expect(caption()).toBe('Joanne McCreary')
  })

  it('shows nothing for a file name without a separator', () => {
    showFile('IMG2096.jpeg')
    expect(caption()).toBe('')
  })

  it('does not treat hyphens without spaces as a separator', () => {
    showFile('2026-11-26-beach.jpg')
    expect(caption()).toBe('')
  })

  it('still shows the whole file name when the format asks for name', () => {
    post({ type: 'picframe:config', config: { format: 'name' } })
    showFile('Ben Gnoinski - IMG2096.jpeg')
    expect(caption()).toBe('Ben Gnoinski - IMG2096.jpeg')
  })
})
