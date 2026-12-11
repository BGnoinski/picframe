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
const panelJs = readFileSync(resolve(pluginsDir, '_shared/panel.js'), 'utf8')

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
  new Function(panelJs)()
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
    screen_wake_timeout: 300,
    screen_wake_timeout_choices: [0, 300, 1800, 3600],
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
    answer(sent[0], snapshot({ screen_schedule: true }))
    const note = document.getElementById('scheduleNote')!.textContent ?? ''
    expect(note).toContain('Off at 10:00 PM, back on at 7:00 AM.')
  })

  it('uses 24-hour times on a 24-hour clock', () => {
    answer(sent[0], snapshot({ clock_format: '24h', screen_schedule: true }))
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

  it('hides the times and wake choices while the schedule is off', () => {
    answer(sent[0], snapshot())
    expect(document.getElementById('scheduleDetails')!.hidden).toBe(true)
  })

  it('steps a time locally and only saves on Save', () => {
    answer(sent[0], snapshot({ screen_schedule: true }))
    stepButton('off', 60).click()
    stepButton('off', 15).click()
    expect(timeValue('off')).toBe('11:15 PM')
    expect(document.getElementById('scheduleSave')!.hidden).toBe(false)
    expect(sent.filter(m => m.request === 'set')).toEqual([])

    document.getElementById('scheduleSaveBtn')!.click()
    const set = sent.find(m => m.request === 'set')!
    expect(set).toMatchObject({ setting: 'screen_off_time', value: '23:15' })
  })

  it('snaps to the step grid and wraps past midnight', () => {
    answer(sent[0], snapshot({ screen_schedule: true, screen_off_time: '23:50' }))
    stepButton('off', 15).click()
    expect(timeValue('off')).toBe('12:00 AM')
    stepButton('off', -15).click()
    expect(timeValue('off')).toBe('11:45 PM')
  })

  it('saves both times one after the other', () => {
    answer(sent[0], snapshot({ screen_schedule: true }))
    stepButton('off', 60).click()
    stepButton('on', -60).click()
    document.getElementById('scheduleSaveBtn')!.click()
    const first = sent.filter(m => m.request === 'set')
    expect(first).toHaveLength(1)
    expect(first[0]).toMatchObject({ setting: 'screen_off_time', value: '23:00' })

    answer(first[0], snapshot({ screen_schedule: true, screen_off_time: '23:00' }))
    const second = sent.filter(m => m.request === 'set')
    expect(second).toHaveLength(2)
    expect(second[1]).toMatchObject({ setting: 'screen_on_time', value: '06:00' })
  })

  it('Cancel drops the edited times', () => {
    answer(sent[0], snapshot({ screen_schedule: true }))
    stepButton('on', 15).click()
    document.getElementById('scheduleCancel')!.click()
    expect(timeValue('on')).toBe('7:00 AM')
    expect(document.getElementById('scheduleSave')!.hidden).toBe(true)
  })

  it('offers the wake timeout choices and sends the picked one', () => {
    answer(sent[0], snapshot({ screen_schedule: true }))
    const labels = Array.from(document.querySelectorAll('#wakeChoices button')).map(b =>
      b.textContent?.trim()
    )
    expect(labels).toEqual(['Until morning', '5 min', '30 min', '1 hour'])
    const chosen = document.querySelector('#wakeChoices button.pf-set__chosen')
    expect(chosen?.textContent).toBe('5 min')

    Array.from(document.querySelectorAll<HTMLButtonElement>('#wakeChoices button'))
      .find(b => b.textContent === '30 min')!
      .click()
    const set = sent.find(m => m.request === 'set')!
    expect(set).toMatchObject({ setting: 'screen_wake_timeout', value: 1800 })
  })
})

function stepButton(which: 'off' | 'on', minutes: number): HTMLButtonElement {
  return document.querySelector<HTMLButtonElement>(`[data-step="${which}:${minutes}"]`)!
}

function timeValue(which: 'off' | 'on'): string {
  return document.querySelector(`[data-time="${which}"]`)?.textContent ?? ''
}
