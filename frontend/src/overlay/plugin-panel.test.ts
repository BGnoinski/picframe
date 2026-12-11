import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * Tests for the helpers shared by the built-in overlay panels
 * (`src/picframe/overlay_plugins/_shared/panel.js`). The plugins load it with a
 * classic script tag, so the test runs the same file in happy-dom.
 */

type Result = { ok: boolean; error?: string; data?: unknown }
type Request = (
  name: string,
  extra: Record<string, unknown> | null,
  cb: (r: Result) => void
) => void

interface PicframePanelApi {
  drawQr: (canvas: HTMLCanvasElement, rows: string[] | null, maxSize: number) => boolean
  closePanel: () => void
  createRequester: (options: {
    type: string
    dataKey: string
    idPrefix: string
    timeoutMs: number
  }) => Request
  createIdleClose: (
    closingEl: HTMLElement,
    options?: { isBusy?: () => boolean }
  ) => { arm: () => void }
  renderUploadAddresses: (
    container: HTMLElement,
    hosts: string[],
    port: number,
    addressClass: string
  ) => void
}

// Vitest runs from the frontend directory (see plugin-keyboard.test.ts).
const PANEL_PATH = resolve(process.cwd(), '../src/picframe/overlay_plugins/_shared/panel.js')

let api: PicframePanelApi
let sent: Record<string, unknown>[] = []

beforeAll(() => {
  new Function(readFileSync(PANEL_PATH, 'utf-8'))()
  api = (window as unknown as { PicframePanel: PicframePanelApi }).PicframePanel
})

beforeEach(() => {
  sent = []
  vi.spyOn(window.parent, 'postMessage').mockImplementation((message: unknown) => {
    sent.push(message as Record<string, unknown>)
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  document.body.innerHTML = ''
})

function answer(key: string, value: Record<string, unknown>): void {
  window.dispatchEvent(new MessageEvent('message', { data: { type: 'picframe:data', key, value } }))
}

describe('drawQr', () => {
  it('draws nothing without rows', () => {
    const canvas = document.createElement('canvas')
    expect(api.drawQr(canvas, null, 200)).toBe(false)
    expect(api.drawQr(canvas, [], 200)).toBe(false)
  })

  it('sizes the canvas to whole modules with a quiet zone', () => {
    const canvas = document.createElement('canvas')
    const rows = Array.from({ length: 21 }, () => '1'.repeat(21))

    expect(api.drawQr(canvas, rows, 200)).toBe(true)
    // 21 modules + 4 on each side = 29; floor(200 / 29) = 6 px per module.
    expect(canvas.width).toBe(174)
    expect(canvas.height).toBe(174)
  })
})

describe('createRequester', () => {
  it('sends the request and routes the answer by id', () => {
    const request = api.createRequester({
      type: 'picframe:settings',
      dataKey: 'settings',
      idPrefix: 'settings',
      timeoutMs: 1000
    })
    const results: Result[] = []
    request('set', { setting: 'x', value: 1 }, r => results.push(r))

    expect(sent[0]).toMatchObject({
      type: 'picframe:settings',
      request: 'set',
      setting: 'x',
      value: 1
    })
    const id = sent[0].request_id as string
    expect(id.startsWith('settings-')).toBe(true)

    answer('network', { request_id: id, ok: true })
    answer('settings', { request_id: 'other', ok: true })
    expect(results).toEqual([])

    answer('settings', { request_id: id, ok: true, data: 'snap' })
    answer('settings', { request_id: id, ok: true, data: 'again' })
    expect(results).toEqual([{ request_id: id, ok: true, data: 'snap' }])
  })

  it('answers with an error when the frame does not reply in time', () => {
    vi.useFakeTimers()
    const request = api.createRequester({
      type: 'picframe:network',
      dataKey: 'network',
      idPrefix: 'wifi',
      timeoutMs: 1000
    })
    const results: Result[] = []
    request('scan', null, r => results.push(r))

    vi.advanceTimersByTime(1000)
    expect(results).toEqual([{ ok: false, error: 'The frame did not answer. Try again.' }])
  })
})

describe('createIdleClose', () => {
  it('counts down for the last ten seconds, then asks to close', () => {
    vi.useFakeTimers()
    const closing = document.createElement('div')
    closing.hidden = true
    api.createIdleClose(closing).arm()

    vi.advanceTimersByTime(49_000)
    expect(closing.hidden).toBe(true)
    vi.advanceTimersByTime(1_000)
    expect(closing.hidden).toBe(false)
    expect(closing.textContent).toContain('Closing in 10s')

    vi.advanceTimersByTime(10_000)
    expect(sent).toContainEqual({ type: 'picframe:close' })
  })

  it('waits while a request is running and restarts on a touch', () => {
    vi.useFakeTimers()
    let busy = true
    const closing = document.createElement('div')
    closing.hidden = true
    api.createIdleClose(closing, { isBusy: () => busy }).arm()

    vi.advanceTimersByTime(50_000)
    expect(closing.hidden).toBe(true)

    busy = false
    vi.advanceTimersByTime(45_000)
    document.dispatchEvent(new Event('pointerdown'))
    vi.advanceTimersByTime(49_000)
    expect(closing.hidden).toBe(true)
    expect(sent).toEqual([])
  })
})

describe('renderUploadAddresses', () => {
  it('writes one line per host and leaves out port 80', () => {
    const container = document.createElement('div')
    api.renderUploadAddresses(container, ['frame.local', '10.0.0.5'], 9000, 'addr')
    expect(container.textContent).toBe(
      'Upload photos at http://frame.local:9000/uploador http://10.0.0.5:9000/upload'
    )
    expect(container.querySelectorAll('.addr')).toHaveLength(2)

    const plain = document.createElement('div')
    api.renderUploadAddresses(plain, ['10.0.0.5'], 80, 'addr')
    expect(plain.textContent).toBe('Upload photos at http://10.0.0.5/upload')
  })
})
