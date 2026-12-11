import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Read from disk: the plugin lives outside the frontend root (see textPlugin.test.ts).
const pluginsDir = resolve(
  dirname(fileURLToPath(import.meta.url)),
  '../../../src/picframe/overlay_plugins'
)
const addressHtml = readFileSync(resolve(pluginsDir, 'address/index.html'), 'utf8')
const panelJs = readFileSync(resolve(pluginsDir, '_shared/panel.js'), 'utf8')

/**
 * The built-in web address panel shows the frame's URL as a QR code. The
 * renderer pushes `{ url, qr, hostname }` as `picframe:data` with the key
 * `address`; `url` and `qr` are null while the frame is offline.
 */

let listeners: EventListener[] = []

function loadPlugin(): void {
  const doc = new DOMParser().parseFromString(addressHtml, 'text/html')
  const script = Array.from(doc.querySelectorAll('script'))
    .map(s => s.textContent ?? '')
    .filter(text => text.trim().length > 0)
    .pop()!
  doc.querySelectorAll('script').forEach(s => s.remove())
  document.body.innerHTML = doc.body.innerHTML
  const add = window.addEventListener.bind(window)
  const spy = vi
    .spyOn(window, 'addEventListener')
    .mockImplementation((type: string, listener: unknown, options?: unknown) => {
      if (type === 'message') listeners.push(listener as EventListener)
      add(type, listener as EventListener, options as AddEventListenerOptions)
    })
  new Function(panelJs)()
  new Function(script)()
  spy.mockRestore()
}

function post(data: Record<string, unknown>): void {
  window.dispatchEvent(new MessageEvent('message', { data }))
}

function text(id: string): string {
  return document.getElementById(id)?.textContent ?? ''
}

function qrHidden(): boolean {
  return document.getElementById('qr')!.classList.contains('pf-hidden')
}

describe('address plugin', () => {
  beforeEach(() => {
    listeners = []
    loadPlugin()
  })

  afterEach(() => {
    listeners.forEach(listener => window.removeEventListener('message', listener))
    document.body.innerHTML = ''
  })

  it('asks for Wi-Fi until the frame reports an address', () => {
    expect(qrHidden()).toBe(true)
    expect(text('hint')).toContain('Connect the frame to Wi-Fi')
  })

  it('shows the QR code and the short address once it arrives', () => {
    post({
      type: 'picframe:data',
      key: 'address',
      value: { url: 'http://10.0.0.93:9000/', qr: ['101', '010', '101'], hostname: null }
    })
    expect(qrHidden()).toBe(false)
    expect(text('url')).toBe('10.0.0.93:9000')
    expect(text('hint')).toBe('Scan to open the frame')
  })

  it('goes back to the Wi-Fi hint when the frame goes offline', () => {
    post({
      type: 'picframe:data',
      key: 'address',
      value: { url: 'http://10.0.0.93:9000/', qr: ['1'], hostname: null }
    })
    post({ type: 'picframe:data', key: 'address', value: { url: null, qr: null } })
    expect(qrHidden()).toBe(true)
    expect(text('url')).toBe('')
  })

  it('ignores other plugin data and takes the anchor', () => {
    post({ type: 'picframe:data', key: 'extra_text', value: 'hello', anchor: 'top-left' })
    expect(qrHidden()).toBe(true)
    expect(document.body.dataset.anchor).toBe('top-left')
  })
})
