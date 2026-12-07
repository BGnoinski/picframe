import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect, beforeAll, beforeEach, afterEach } from 'vitest'

/**
 * Tests for the on-screen keyboard shared by the built-in overlay plugins
 * (`src/picframe/overlay_plugins/_shared/keyboard.js`). The plugins load it with
 * a classic script tag, so the test runs the same file in happy-dom and drives
 * it through its buttons.
 */

interface PicframeKeyboardInstance {
  value: () => string
  setValue: (value: string) => void
  clear: () => void
}

interface PicframeKeyboardApi {
  create: (
    container: HTMLElement,
    options?: { maxLength?: number; onChange?: (value: string) => void }
  ) => PicframeKeyboardInstance
}

// Vitest runs from the frontend directory (happy-dom gives modules an http URL,
// so the path cannot be derived from import.meta.url).
const KEYBOARD_PATH = resolve(
  process.cwd(),
  '../src/picframe/overlay_plugins/_shared/keyboard.js'
)

let api: PicframeKeyboardApi
let container: HTMLElement

beforeAll(() => {
  new Function(readFileSync(KEYBOARD_PATH, 'utf-8'))()
  api = (window as unknown as { PicframeKeyboard: PicframeKeyboardApi }).PicframeKeyboard
})

beforeEach(() => {
  container = document.createElement('div')
  document.body.appendChild(container)
})

afterEach(() => {
  container.remove()
})

function press(label: string): void {
  const btn = Array.from(container.querySelectorAll('button')).find(b => b.textContent === label)
  expect(btn, `key ${label}`).toBeTruthy()
  btn!.click()
}

describe('shared plugin keyboard', () => {
  it('types letters and reports every change', () => {
    const changes: string[] = []
    const kb = api.create(container, { onChange: v => changes.push(v) })
    press('a')
    press('b')
    expect(kb.value()).toBe('ab')
    expect(changes).toEqual(['a', 'ab'])
  })

  it('applies Shift to one letter only', () => {
    const kb = api.create(container)
    press('Shift')
    press('A')
    press('b')
    expect(kb.value()).toBe('Ab')
  })

  it('switches to symbols and back', () => {
    const kb = api.create(container)
    press('#+=')
    press('!')
    press('abc')
    press('q')
    expect(kb.value()).toBe('!q')
  })

  it('deletes the last character and types a space', () => {
    const kb = api.create(container)
    press('a')
    press('Space')
    press('b')
    press('Del')
    expect(kb.value()).toBe('a ')
  })

  it('stops at the maximum length', () => {
    const kb = api.create(container, { maxLength: 2 })
    press('a')
    press('b')
    press('c')
    expect(kb.value()).toBe('ab')
  })

  it('clears the text and reports it', () => {
    const changes: string[] = []
    const kb = api.create(container, { onChange: v => changes.push(v) })
    press('a')
    kb.clear()
    expect(kb.value()).toBe('')
    expect(changes).toEqual(['a', ''])
  })

  it('replaces the text without reporting a change', () => {
    const changes: string[] = []
    const kb = api.create(container, { maxLength: 3, onChange: v => changes.push(v) })
    kb.setValue('abcdef')
    expect(kb.value()).toBe('abc')
    expect(changes).toEqual([])
  })

  it('adds its style to the page once', () => {
    api.create(container)
    api.create(container)
    expect(document.querySelectorAll('#pf-kb-style')).toHaveLength(1)
  })
})
