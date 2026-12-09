import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// Read from disk: the plugins live outside the frontend root (see textPlugin.test.ts).
const pluginsDir = resolve(
  dirname(fileURLToPath(import.meta.url)),
  '../../../src/picframe/overlay_plugins'
)
const settingsHtml = readFileSync(resolve(pluginsDir, 'settings/index.html'), 'utf8')
const keyboardJs = readFileSync(resolve(pluginsDir, '_shared/keyboard.js'), 'utf8')

/**
 * The built-in touchscreen Settings panel. It asks the frame for a snapshot
 * (`picframe:settings` request `status`) and sends `set` requests; answers
 * arrive as `picframe:data` with the key `settings`.
 */

type Sent = Record<string, unknown>

let listeners: EventListener[] = []
let sent: Sent[] = []

function loadPlugin(): void {
  const doc = new DOMParser().parseFromString(settingsHtml, 'text/html')
  const inline = Array.from(doc.querySelectorAll('script'))
    .map(s => s.textContent ?? '')
    .filter(text => text.trim().length > 0)
    .pop()!
  doc.querySelectorAll('script').forEach(s => s.remove())
  document.body.innerHTML = doc.body.innerHTML
  vi.spyOn(window.parent, 'postMessage').mockImplementation((message: unknown) => {
    sent.push(message as Sent)
  })
  const add = window.addEventListener.bind(window)
  const spy = vi
    .spyOn(window, 'addEventListener')
    .mockImplementation((type: string, listener: unknown, options?: unknown) => {
      if (type === 'message') listeners.push(listener as EventListener)
      add(type, listener as EventListener, options as AddEventListenerOptions)
    })
  new Function(keyboardJs)()
  new Function(inline)()
  spy.mockRestore()
}

function answer(request: Sent, data: Record<string, unknown>): void {
  window.dispatchEvent(
    new MessageEvent('message', {
      data: {
        type: 'picframe:data',
        key: 'settings',
        value: { request_id: request.request_id, request: request.request, ok: true, data }
      }
    })
  )
}

function snapshot(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    uploads: false,
    upload_auth: false,
    clock_format: '12h',
    slide_seconds: 60,
    slide_seconds_choices: [10, 30, 60],
    picture_fit: 'blur',
    media_types: 'all',
    media_types_choices: ['all', 'images', 'videos'],
    screen_schedule: false,
    screen_off_time: '22:00',
    screen_on_time: '07:00',
    password_set: false,
    protection: 'none',
    upload: {},
    ...overrides
  }
}

function scheduleButton(label: string): HTMLButtonElement {
  const buttons = document.querySelectorAll<HTMLButtonElement>('#scheduleChoices button')
  return Array.from(buttons).find(b => b.textContent?.trim() === label)!
}

describe('settings plugin: screen schedule', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    listeners = []
    sent = []
    loadPlugin()
  })

  afterEach(() => {
    listeners.forEach(listener => window.removeEventListener('message', listener))
    vi.restoreAllMocks()
    vi.useRealTimers()
    document.body.innerHTML = ''
  })

  it('shows the schedule times in the clock format', () => {
    answer(sent[0], snapshot())
    const note = document.getElementById('scheduleNote')!.textContent ?? ''
    expect(note).toContain('Off at 10:00 PM, back on at 7:00 AM.')
  })

  it('uses 24-hour times on a 24-hour clock', () => {
    answer(sent[0], snapshot({ clock_format: '24h' }))
    expect(document.getElementById('scheduleNote')!.textContent).toContain(
      'Off at 22:00, back on at 07:00.'
    )
  })

  it('sends screen_schedule when turned on', () => {
    answer(sent[0], snapshot())
    scheduleButton('On').click()
    const set = sent.find(m => m.request === 'set')!
    expect(set).toMatchObject({
      type: 'picframe:settings',
      setting: 'screen_schedule',
      value: true
    })
  })
})
