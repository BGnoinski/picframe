import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { Dock, brightnessPercent, MIN_BRIGHTNESS_PERCENT } from './dock'
import type { DockCallbacks } from './dock'
import type { OverlayShellConfig, PluginEntry } from './types'

/**
 * Dock keyboard-navigation tests (#777): the delegated Tab-wrap focus trap on
 * `#pf-dock` and focus restoration across `render()`'s `replaceChildren`.
 *
 * The dock is driven directly (not via the shell JS bridge) so the assertions
 * isolate the dock's own DOM/listener behavior. `happy-dom` synthetic
 * `KeyboardEvent`s do not run the browser's default Tab focus-move, so the
 * wrap tests rely on the handler's explicit `.focus()` call; the middle-button
 * test asserts the handler does *not* wrap (focus stays put).
 */

let dockRoot: HTMLElement
let content: HTMLElement
let dock: Dock
const callbacks: DockCallbacks = {
  onVisiblePluginsChange: () => {},
  onOnScreenPluginsChange: () => {},
  onAction: () => {},
  onBrightness: () => {}
}

beforeEach(() => {
  content = document.createElement('div')
  content.id = 'pf-content'
  dockRoot = document.createElement('div')
  dockRoot.id = 'overlay-root'
  document.body.append(content, dockRoot)
  dock = new Dock(content, dockRoot, callbacks)
})

afterEach(() => {
  dock.destroy()
  dockRoot.remove()
  content.remove()
})

function makePlugin(id: string): PluginEntry {
  return {
    id,
    name: id,
    icon: '🖼',
    position: 'bottom-center',
    // about:blank avoids happy-dom's "file:" scheme fetch errors while still
    // mounting a real iframe (the src is irrelevant to the dock DOM/trap).
    entry_uri: 'about:blank'
  }
}

/** Apply a config; unspecified fields fall back to a two-plugin baseline. */
function apply(overrides: Partial<OverlayShellConfig> = {}): void {
  dock.applyConfig({
    enabled: true,
    enabled_plugins: ['a', 'b'],
    visible_plugins: ['a'],
    idle_hide_seconds: 5,
    _plugins: [makePlugin('a'), makePlugin('b')],
    ...overrides
  } as OverlayShellConfig)
}

function dockEl(): HTMLElement {
  return document.getElementById('pf-dock')!
}

function icons(): HTMLButtonElement[] {
  return Array.from(dockEl().querySelectorAll<HTMLButtonElement>('.pf-dock-icon'))
}

/** Dispatch a Tab (or Shift+Tab) keydown on the currently-focused element so it
 * bubbles to the dock's delegated listener. */
function tab(shift = false): void {
  document.activeElement?.dispatchEvent(
    new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, shiftKey: shift })
  )
}

describe('Dock Tab-wrap focus trap (#777)', () => {
  it('wraps Tab from the last dock icon to the first', () => {
    apply()
    const btns = icons()
    // Dock row: prev | toggle | next | icon-a | icon-b | danger — last is the
    // danger trigger.
    btns[btns.length - 1].focus()
    expect(document.activeElement).toBe(btns[btns.length - 1])
    tab(false)
    expect(document.activeElement).toBe(btns[0])
  })

  it('wraps Shift+Tab from the first dock icon to the last', () => {
    apply()
    const btns = icons()
    btns[0].focus()
    tab(true)
    expect(document.activeElement).toBe(btns[btns.length - 1])
  })

  it('does not wrap Tab from a middle button (native move, no forced wrap)', () => {
    apply()
    const btns = icons()
    // A middle button (toggle, index 1) — neither first nor last, so the trap
    // must not intercept. Synthetic Tab has no default action in happy-dom, so
    // focus stays put; the assertion is that the handler did not wrap.
    btns[1].focus()
    tab(false)
    expect(document.activeElement).toBe(btns[1])
  })

  it('keeps focus inside #pf-dock after Tab on the last icon', () => {
    apply()
    const btns = icons()
    btns[btns.length - 1].focus()
    tab(false)
    expect(dockEl().contains(document.activeElement)).toBe(true)
  })

  it('survives a re-render: the trap still wraps after replaceChildren', () => {
    apply()
    // Re-apply to force a rebuild (new #pf-dock children, same dock element).
    apply()
    const btns = icons()
    btns[btns.length - 1].focus()
    tab(false)
    expect(document.activeElement).toBe(btns[0])
  })
})

describe('Dock focus restoration across re-render (#777)', () => {
  it('restores focus to the rebuilt plugin icon after a config push', () => {
    apply()
    const pluginIcon = dockEl().querySelector<HTMLButtonElement>(
      '.pf-dock-icon[data-plugin-id="a"]'
    )!
    pluginIcon.focus()
    expect(document.activeElement).toBe(pluginIcon)
    // Re-apply (triggers render() with replaceChildren).
    apply()
    const rebuilt = dockEl().querySelector<HTMLButtonElement>('.pf-dock-icon[data-plugin-id="a"]')!
    expect(rebuilt).not.toBe(pluginIcon) // a brand-new node
    expect(document.activeElement).toBe(rebuilt)
  })

  it('restores focus to the rebuilt transport button by data-dock-role', () => {
    apply()
    const toggle = dockEl().querySelector<HTMLButtonElement>(
      '.pf-dock-icon[data-dock-role="toggle"]'
    )!
    toggle.focus()
    apply()
    const rebuilt = dockEl().querySelector<HTMLButtonElement>(
      '.pf-dock-icon[data-dock-role="toggle"]'
    )!
    expect(rebuilt).not.toBe(toggle)
    expect(document.activeElement).toBe(rebuilt)
  })

  it('does not throw when the focused plugin is removed by the new config', () => {
    apply()
    const pluginIcon = dockEl().querySelector<HTMLButtonElement>(
      '.pf-dock-icon[data-plugin-id="a"]'
    )!
    pluginIcon.focus()
    // Disable 'a' and drop it from the plugin list in the next push.
    apply({ enabled_plugins: ['b'], visible_plugins: ['b'], _plugins: [makePlugin('b')] })
    expect(dockEl().querySelector('.pf-dock-icon[data-plugin-id="a"]')).toBeNull()
    // No throw; focus simply falls back to <body> (no matching rebuilt button).
    expect(document.activeElement).toBe(document.body)
  })
})
describe('Dock backward-Shift+Tab sentinel (#781)', () => {
  /** Dispatch a `focusin` on the dock sentinel with `related` as the element
   *  that lost focus: the first dock icon for a backward Shift+Tab wrap, or
   *  `null` for a forward entry from outside the webview. `bubbles: true` so it
   *  reaches the sentinel's listener. */
  function sentinelFocusin(related: EventTarget | null): void {
    const sentinel = dockEl().querySelector<HTMLElement>('.pf-dock-sentinel')!
    sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: related }))
  }

  it('wraps to the last icon when backward Shift+Tab lands on the sentinel', () => {
    apply()
    const btns = icons()
    btns[0].focus()
    // Backward Shift+Tab from the first icon lands on the sentinel (the
    // previous DOM focusable) instead of escaping the webview; the sentinel
    // redirects to the last icon.
    sentinelFocusin(btns[0])
    expect(document.activeElement).toBe(btns[btns.length - 1])
  })

  it('focuses the first icon on forward entry from outside the webview', () => {
    apply()
    const btns = icons()
    // Focus arriving at the sentinel from <body>/null (forward entry) goes to
    // the first dock icon, not the last.
    sentinelFocusin(null)
    expect(document.activeElement).toBe(btns[0])
  })

  it('is a no-op when the dock has no focusable icons (no throw)', () => {
    apply()
    const sentinel = dockEl().querySelector<HTMLElement>('.pf-dock-sentinel')!
    // Strip every dock icon so the handler's empty-guard is exercised; the
    // sentinel must not throw or strand focus on itself.
    dockEl()
      .querySelectorAll('.pf-dock-icon')
      .forEach(el => el.remove())
    expect(() => sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))).not.toThrow()
    expect(document.activeElement).not.toBe(sentinel)
  })

  it('survives a re-render: the sentinel still wraps after replaceChildren', () => {
    apply()
    apply() // force a rebuild (new #pf-dock children, same sentinel node)
    const btns = icons()
    btns[0].focus()
    sentinelFocusin(btns[0])
    expect(document.activeElement).toBe(btns[btns.length - 1])
  })
})

describe('Danger dropdown keyboard navigation (#777)', () => {
  /** Click the danger (power) trigger to open the dropdown. */
  function openDanger(): HTMLButtonElement {
    const trigger = dockEl().querySelector<HTMLButtonElement>('.pf-dock-danger')!
    trigger.click()
    return trigger
  }

  /** All menu items in the currently-open danger dropdown. */
  function dangerItems(): HTMLButtonElement[] {
    return Array.from(dockRoot.querySelectorAll<HTMLButtonElement>('.pf-danger-item'))
  }

  /** Dispatch a keydown on the currently-focused element. `bubbles: true`
   *  ensures the event flows through the capture-phase window listener. */
  function keydown(key: string, shift = false): void {
    document.activeElement?.dispatchEvent(
      new KeyboardEvent('keydown', { key, bubbles: true, shiftKey: shift })
    )
  }

  it('focuses the first menu item on open', () => {
    apply()
    openDanger()
    const items = dangerItems()
    expect(items.length).toBeGreaterThan(0)
    expect(document.activeElement).toBe(items[0])
  })

  it('wraps Tab from the last menu item to the first', () => {
    apply()
    openDanger()
    const items = dangerItems()
    items[items.length - 1].focus()
    keydown('Tab')
    expect(document.activeElement).toBe(items[0])
  })

  it('wraps Shift+Tab from the first menu item to the last', () => {
    apply()
    openDanger()
    const items = dangerItems()
    items[0].focus()
    keydown('Tab', true)
    expect(document.activeElement).toBe(items[items.length - 1])
  })

  it('cycles items forward with ArrowDown (wraps last→first)', () => {
    apply()
    openDanger()
    const items = dangerItems()
    items[0].focus()
    keydown('ArrowDown')
    expect(document.activeElement).toBe(items[1])
    // Wrap from the last item back to the first.
    items[items.length - 1].focus()
    keydown('ArrowDown')
    expect(document.activeElement).toBe(items[0])
  })

  it('cycles items backward with ArrowUp (wraps first→last)', () => {
    apply()
    openDanger()
    const items = dangerItems()
    items[1].focus()
    keydown('ArrowUp')
    expect(document.activeElement).toBe(items[0])
    // Wrap from the first item back to the last.
    items[0].focus()
    keydown('ArrowUp')
    expect(document.activeElement).toBe(items[items.length - 1])
  })

  it('closes on Escape and refocuses the danger trigger', () => {
    apply()
    const trigger = openDanger()
    expect(dangerItems().length).toBeGreaterThan(0)
    keydown('Escape')
    expect(dangerItems()).toHaveLength(0)
    expect(document.activeElement).toBe(trigger)
  })

  it('does not wrap Tab to the first dock button when the menu is open', () => {
    apply()
    const btns = icons()
    const trigger = openDanger()
    // The trigger is the last dock icon — Tab on it would normally wrap to the
    // first dock button, but the dangerOpen guard lets Tab flow natively into
    // the menu instead. happy-dom does not perform the native focus-move, so
    // the assertion is that focus does NOT wrap to btns[0].
    expect(trigger).toBe(btns[btns.length - 1])
    trigger.focus()
    keydown('Tab')
    expect(document.activeElement).not.toBe(btns[0])
  })

  it('inserts a leading sentinel as the first dropdown child (#781)', () => {
    apply()
    openDanger()
    const dropdown = dockRoot.querySelector('#pf-danger-dropdown')!
    expect(dropdown.firstElementChild).toBeTruthy()
    expect(dropdown.firstElementChild!.classList.contains('pf-dropdown-sentinel')).toBe(true)
    expect(dropdown.firstElementChild!.getAttribute('tabindex')).toBe('0')
  })

  it('wraps to the last item when backward Shift+Tab lands on the sentinel', () => {
    apply()
    openDanger()
    const items = dangerItems()
    items[0].focus()
    // Backward Shift+Tab from the first item lands on the sentinel (the
    // previous DOM focusable) instead of escaping to the danger trigger; the
    // sentinel redirects to the last item.
    const sentinel = dockRoot.querySelector<HTMLElement>('.pf-dropdown-sentinel')!
    sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: items[0] }))
    expect(document.activeElement).toBe(items[items.length - 1])
  })

  it('focuses the first item on forward entry to the sentinel', () => {
    apply()
    openDanger()
    const items = dangerItems()
    // Focus arriving at the sentinel from the trigger/null (forward entry) goes
    // to the first menu item, not the last.
    const sentinel = dockRoot.querySelector<HTMLElement>('.pf-dropdown-sentinel')!
    sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: null }))
    expect(document.activeElement).toBe(items[0])
  })

  it('sentinel is removed when the dropdown closes', () => {
    apply()
    openDanger()
    expect(dockRoot.querySelector('.pf-dropdown-sentinel')).not.toBeNull()
    keydown('Escape')
    expect(dockRoot.querySelector('.pf-dropdown-sentinel')).toBeNull()
  })
})

describe('Confirm modal backward-Shift+Tab sentinel (#781)', () => {
  /** Open the danger dropdown then click the first item to bring up the confirm
   *  modal. Returns the Cancel/Confirm buttons inside the open modal. */
  function openConfirmModal(): { cancel: HTMLButtonElement; ok: HTMLButtonElement } {
    const trigger = dockEl().querySelector<HTMLButtonElement>('.pf-dock-danger')!
    trigger.click()
    const items = Array.from(dockRoot.querySelectorAll<HTMLButtonElement>('.pf-danger-item'))
    items[0].click()
    const cancel = dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-cancel')!
    const ok = dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-ok')!
    return { cancel, ok }
  }

  it('inserts a leading sentinel as the first modal child (#781)', () => {
    apply()
    openConfirmModal()
    const modal = dockRoot.querySelector('#pf-confirm-modal')!
    expect(modal.firstElementChild).toBeTruthy()
    expect(modal.firstElementChild!.classList.contains('pf-modal-sentinel')).toBe(true)
    expect(modal.firstElementChild!.getAttribute('tabindex')).toBe('0')
  })

  it('wraps to Confirm when backward Shift+Tab lands on the sentinel', () => {
    apply()
    const { cancel, ok } = openConfirmModal()
    cancel.focus()
    // Backward Shift+Tab from Cancel (the first focusable) lands on the sentinel
    // (the previous DOM focusable) instead of escaping the modal to whatever
    // precedes the backdrop; the sentinel redirects to Confirm (the last).
    const sentinel = dockRoot.querySelector<HTMLElement>('.pf-modal-sentinel')!
    sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: cancel }))
    expect(document.activeElement).toBe(ok)
  })

  it('focuses Cancel on forward entry to the sentinel', () => {
    apply()
    const { cancel, ok } = openConfirmModal()
    // Focus arriving at the sentinel from outside the modal (forward entry) goes
    // to Cancel (the first button), not Confirm (the last).
    const sentinel = dockRoot.querySelector<HTMLElement>('.pf-modal-sentinel')!
    sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: null }))
    expect(document.activeElement).toBe(cancel)
    expect(document.activeElement).not.toBe(ok)
  })

  it('is a no-op when the modal has no buttons (no throw)', () => {
    apply()
    openConfirmModal()
    const sentinel = dockRoot.querySelector<HTMLElement>('.pf-modal-sentinel')!
    // Strip the action buttons so the handler's empty-guard is exercised; the
    // sentinel must not throw or strand focus on itself.
    dockRoot.querySelectorAll('.pf-confirm-btn').forEach(el => el.remove())
    expect(() =>
      sentinel.dispatchEvent(new FocusEvent('focusin', { bubbles: true, relatedTarget: null }))
    ).not.toThrow()
  })

  it('sentinel is removed when the modal closes', () => {
    apply()
    openConfirmModal()
    expect(dockRoot.querySelector('.pf-modal-sentinel')).not.toBeNull()
    // Escape on the focused Cancel button closes the modal.
    const cancel = dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-cancel')!
    cancel.focus()
    cancel.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    expect(dockRoot.querySelector('.pf-modal-sentinel')).toBeNull()
    expect(dockRoot.querySelector('#pf-confirm-backdrop')).toBeNull()
  })
})

describe('Dock two-state Play/Pause toggle (#783)', () => {
  function toggle(): HTMLButtonElement {
    return dockEl().querySelector<HTMLButtonElement>('.pf-dock-icon[data-dock-role="toggle"]')!
  }

  /** The toggle icon is now an inline SVG (font-independent, `currentColor`),
   * so the assertions check the SVG shape (`<rect>` = pause, `<polygon>` =
   * play) rather than a bare Unicode glyph, plus the `aria-label` for the
   * semantic state. This proves both the visual icon and the label flip. */
  function expectPause(btn: HTMLButtonElement): void {
    expect(btn.querySelector('svg')).not.toBeNull()
    expect(btn.innerHTML).toContain('<rect')
    expect(btn.getAttribute('aria-label')).toBe('Pause')
  }

  function expectPlay(btn: HTMLButtonElement): void {
    expect(btn.querySelector('svg')).not.toBeNull()
    expect(btn.innerHTML).toContain('<polygon')
    expect(btn.getAttribute('aria-label')).toBe('Play')
  }

  it('shows the Pause icon while playing (default)', () => {
    apply()
    expectPause(toggle())
  })

  it('flips to the Play icon when paused', () => {
    apply()
    dock.setPlaybackState('PAUSED')
    expectPlay(toggle())
  })

  it('reverts to the Pause icon on resume', () => {
    apply()
    dock.setPlaybackState('PAUSED')
    dock.setPlaybackState('PLAYING')
    expectPause(toggle())
  })

  it('treats transitioning/preparing-video as playing', () => {
    apply()
    dock.setPlaybackState('TRANSITIONING')
    expectPause(toggle())
    dock.setPlaybackState('PREPARING_VIDEO')
    expectPause(toggle())
  })

  it('is a no-op when the state does not change', () => {
    apply()
    const before = toggle()
    // Same playing family -> no DOM change.
    dock.setPlaybackState('PLAYING')
    const after = toggle()
    expect(after).toBe(before)
    expectPause(after)
  })

  it('reflects the paused icon in the initial render after a state push', () => {
    apply()
    dock.setPlaybackState('PAUSED')
    // A subsequent config push rebuilds the dock; the rebuilt toggle must
    // reflect the paused state, not the default.
    apply()
    expectPlay(toggle())
  })
})

describe('Dock orientation button', () => {
  const actions: string[] = []
  const originalOnAction = callbacks.onAction

  beforeEach(() => {
    actions.length = 0
    callbacks.onAction = action => {
      actions.push(action)
    }
  })

  afterEach(() => {
    callbacks.onAction = originalOnAction
  })

  function orientationButton(): HTMLButtonElement | null {
    return dockEl().querySelector<HTMLButtonElement>('[data-dock-role="rotate_display"]')
  }

  it('is hidden when the config carries no rotation state', () => {
    apply()
    expect(orientationButton()).toBeNull()
  })

  it('is hidden when the output cannot be rotated', () => {
    apply({ display_rotation: { available: false, rotation: 0, portrait: false } })
    expect(orientationButton()).toBeNull()
  })

  it('offers landscape while the picture is portrait', () => {
    apply({ display_rotation: { available: true, rotation: 0, portrait: true } })
    const btn = orientationButton()!
    expect(btn.getAttribute('aria-label')).toBe('Switch to landscape')
    expect(btn.querySelector('svg')).toBeTruthy()
  })

  it('offers portrait while the picture is landscape', () => {
    apply({ display_rotation: { available: true, rotation: 90, portrait: false } })
    expect(orientationButton()!.getAttribute('aria-label')).toBe('Switch to portrait')
  })

  it('sits just before the system (danger) button', () => {
    apply({ display_rotation: { available: true, rotation: 0, portrait: true } })
    const btn = orientationButton()!
    expect(btn.nextElementSibling?.classList.contains('pf-dock-danger')).toBe(true)
  })

  it('asks for confirmation before emitting rotate_display', () => {
    apply({ display_rotation: { available: true, rotation: 0, portrait: true } })
    orientationButton()!.click()
    expect(actions).toEqual([])
    expect(dockRoot.querySelector('#pf-confirm-title')!.textContent).toBe('Switch to landscape?')
    dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-ok')!.click()
    expect(actions).toEqual(['rotate_display'])
  })

  it('does nothing when the confirmation is cancelled', () => {
    apply({ display_rotation: { available: true, rotation: 0, portrait: true } })
    orientationButton()!.click()
    dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-cancel')!.click()
    expect(actions).toEqual([])
    expect(dockRoot.querySelector('#pf-confirm-modal')).toBeNull()
  })

  it('hides again when a later config drops the rotation state', () => {
    apply({ display_rotation: { available: true, rotation: 0, portrait: true } })
    apply()
    expect(orientationButton()).toBeNull()
  })
})

describe('Dock media button', () => {
  const actions: string[] = []
  const originalOnAction = callbacks.onAction

  beforeEach(() => {
    actions.length = 0
    callbacks.onAction = action => {
      actions.push(action)
    }
  })

  afterEach(() => {
    callbacks.onAction = originalOnAction
  })

  function mediaButton(): HTMLButtonElement | null {
    return dockEl().querySelector<HTMLButtonElement>('[data-dock-role="media_types"]')
  }

  function menu(): HTMLElement | null {
    return dockRoot.querySelector<HTMLElement>('#pf-danger-dropdown')
  }

  function menuItems(): HTMLButtonElement[] {
    return Array.from(menu()?.querySelectorAll<HTMLButtonElement>('.pf-danger-item') ?? [])
  }

  it('is hidden when the config carries no media_types', () => {
    apply()
    expect(mediaButton()).toBeNull()
  })

  it('is hidden for an unknown media_types value', () => {
    apply({ media_types: 'gifs' as never })
    expect(mediaButton()).toBeNull()
  })

  it('shows the current choice with an icon and label', () => {
    apply({ media_types: 'videos' })
    const btn = mediaButton()!
    expect(btn.getAttribute('aria-label')).toBe('Showing: Videos only')
    expect(btn.getAttribute('data-media-types')).toBe('videos')
    expect(btn.getAttribute('aria-haspopup')).toBe('menu')
    expect(btn.querySelector('svg')).toBeTruthy()
  })

  it('uses a different icon for each choice', () => {
    const icons = (['all', 'images', 'videos'] as const).map(choice => {
      apply({ media_types: choice })
      return mediaButton()!.innerHTML
    })
    expect(new Set(icons).size).toBe(3)
  })

  it('sits with the playback controls, right after next', () => {
    apply({ media_types: 'all' })
    expect(mediaButton()!.previousElementSibling?.getAttribute('data-dock-role')).toBe('next')
  })

  it('opens a three-choice menu with the current choice checked and focused', () => {
    apply({ media_types: 'images' })
    mediaButton()!.click()
    const items = menuItems()
    expect(items.map(item => item.textContent)).toEqual([
      'Photos and videos',
      'Photos only',
      'Videos only'
    ])
    expect(items.map(item => item.getAttribute('role'))).toEqual([
      'menuitemradio',
      'menuitemradio',
      'menuitemradio'
    ])
    expect(items.map(item => item.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false'])
    expect(document.activeElement).toBe(items[1])
    expect(mediaButton()!.getAttribute('aria-expanded')).toBe('true')
    expect(actions).toEqual([])
  })

  it('sends the picked choice without a confirm and updates the icon at once', () => {
    apply({ media_types: 'all' })
    mediaButton()!.click()
    menuItems()[2].click()
    expect(actions).toEqual(['show_videos'])
    expect(menu()).toBeNull()
    expect(dockRoot.querySelector('#pf-confirm-modal')).toBeNull()
    const btn = mediaButton()!
    expect(btn.getAttribute('aria-label')).toBe('Showing: Videos only')
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(document.activeElement).toBe(btn)
  })

  it('sends nothing when the current choice is picked again', () => {
    apply({ media_types: 'images' })
    mediaButton()!.click()
    menuItems()[1].click()
    expect(actions).toEqual([])
    expect(menu()).toBeNull()
  })

  it('closes its menu on a second tap', () => {
    apply({ media_types: 'all' })
    mediaButton()!.click()
    mediaButton()!.click()
    expect(menu()).toBeNull()
    expect(mediaButton()!.getAttribute('aria-expanded')).toBe('false')
  })

  it('closes on Escape and returns focus to the button', () => {
    apply({ media_types: 'all' })
    mediaButton()!.click()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(menu()).toBeNull()
    expect(document.activeElement).toBe(mediaButton())
  })

  it('swaps to the system menu when the power button is tapped', () => {
    apply({ media_types: 'all' })
    mediaButton()!.click()
    dockEl().querySelector<HTMLButtonElement>('.pf-dock-danger')!.click()
    const items = menuItems()
    expect(items[0].textContent).toBe('Display Off')
    expect(items[0].getAttribute('role')).toBe('menuitem')
    expect(items[0].hasAttribute('aria-checked')).toBe(false)
    expect(mediaButton()!.getAttribute('aria-expanded')).toBe('false')
    expect(dockEl().querySelector('.pf-dock-danger')!.getAttribute('aria-expanded')).toBe('true')
  })

  it('follows a later config push from elsewhere', () => {
    apply({ media_types: 'all' })
    apply({ media_types: 'images' })
    expect(mediaButton()!.getAttribute('aria-label')).toBe('Showing: Photos only')
  })
})

describe('Dock remove button', () => {
  const actions: string[] = []
  const originalOnAction = callbacks.onAction

  beforeEach(() => {
    actions.length = 0
    callbacks.onAction = action => {
      actions.push(action)
    }
  })

  afterEach(() => {
    callbacks.onAction = originalOnAction
  })

  function removeButton(): HTMLButtonElement {
    return dockEl().querySelector<HTMLButtonElement>('[data-dock-role="trash_current"]')!
  }

  it('sits with the playback controls', () => {
    apply()
    expect(removeButton().previousElementSibling?.getAttribute('data-dock-role')).toBe('next')
    expect(removeButton().getAttribute('aria-label')).toBe('Remove from frame')
  })

  it('asks before moving what is on screen to the recycle bin', () => {
    apply()
    removeButton().click()
    expect(actions).toEqual([])
    expect(dockRoot.querySelector('#pf-confirm-title')!.textContent).toBe(
      'Remove this from the frame?'
    )
    dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-ok')!.click()
    expect(actions).toEqual(['trash_current'])
  })

  it('does nothing when cancelled', () => {
    apply()
    removeButton().click()
    dockRoot.querySelector<HTMLButtonElement>('.pf-confirm-cancel')!.click()
    expect(actions).toEqual([])
  })
})

describe('Dock brightness slider', () => {
  const sent: Array<number | null> = []
  const originalOnBrightness = callbacks.onBrightness

  beforeEach(() => {
    sent.length = 0
    callbacks.onBrightness = value => {
      sent.push(value)
    }
  })

  afterEach(() => {
    callbacks.onBrightness = originalOnBrightness
    vi.useRealTimers()
  })

  function brightnessButton(): HTMLButtonElement {
    return dockEl().querySelector<HTMLButtonElement>('[data-dock-role="brightness"]')!
  }

  function slider(): HTMLInputElement | null {
    return dockRoot.querySelector<HTMLInputElement>('.pf-brightness__slider')
  }

  it('sits with the system controls, before the system button', () => {
    apply()
    expect(brightnessButton().nextElementSibling?.classList.contains('pf-dock-danger')).toBe(true)
  })

  it('opens a slider and asks for the current level', () => {
    apply()
    brightnessButton().click()
    expect(slider()).toBeTruthy()
    expect(slider()!.min).toBe(String(MIN_BRIGHTNESS_PERCENT))
    expect(sent).toEqual([null])
    expect(brightnessButton().getAttribute('aria-expanded')).toBe('true')
  })

  it('moves the slider to the level the frame reports', () => {
    apply()
    brightnessButton().click()
    dock.applyBrightness(0.42)
    expect(slider()!.value).toBe('42')
    expect(dockRoot.querySelector('.pf-brightness__value')!.textContent).toBe('42%')
  })

  it('never shows a level below the minimum', () => {
    apply()
    brightnessButton().click()
    dock.applyBrightness(0.01)
    expect(slider()!.value).toBe(String(MIN_BRIGHTNESS_PERCENT))
  })

  it('sends the level as the slider moves, at most every 150 ms, and the final value', () => {
    vi.useFakeTimers()
    apply()
    brightnessButton().click()
    sent.length = 0
    const input = slider()!
    for (const value of ['30', '31', '32']) {
      input.value = value
      input.dispatchEvent(new Event('input'))
    }
    expect(sent).toEqual([0.3])
    vi.advanceTimersByTime(200)
    expect(sent).toEqual([0.3, 0.32])
    input.value = '50'
    input.dispatchEvent(new Event('change'))
    expect(sent).toEqual([0.3, 0.32, 0.5])
  })

  it('keeps a moved slider where the user put it when a late answer arrives', () => {
    apply()
    brightnessButton().click()
    const input = slider()!
    input.value = '70'
    input.dispatchEvent(new Event('input'))
    dock.applyBrightness(0.2)
    expect(input.value).toBe('70')
  })

  it('closes on a second tap and on Escape', () => {
    apply()
    brightnessButton().click()
    brightnessButton().click()
    expect(slider()).toBeNull()
    brightnessButton().click()
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(slider()).toBeNull()
  })

  it('keeps arrow keys away from the photo shortcuts while open', () => {
    apply()
    brightnessButton().click()
    const seen: string[] = []
    const listener = (e: KeyboardEvent) => seen.push(e.key)
    window.addEventListener('keydown', listener)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }))
    window.removeEventListener('keydown', listener)
    expect(seen).toEqual([])
  })
})

describe('brightnessPercent', () => {
  it('rounds to whole percent within the slider range', () => {
    expect(brightnessPercent(0.064)).toBe(6)
    expect(brightnessPercent(0)).toBe(MIN_BRIGHTNESS_PERCENT)
    expect(brightnessPercent(1.5)).toBe(100)
  })
})

describe('Dock with_dock panels (web address)', () => {
  function addressPlugin(): PluginEntry {
    return { ...makePlugin('address'), trigger: ['with_dock'], position: 'top-left' }
  }

  function panel(id: string): HTMLElement | null {
    return content.querySelector<HTMLElement>(`#pf-plugin-panel-${id}`)
  }

  it('gets no dock icon but is always mounted, even when not in visible_plugins', () => {
    apply({
      enabled_plugins: ['a', 'address'],
      visible_plugins: [],
      _plugins: [makePlugin('a'), addressPlugin()]
    })
    expect(dockEl().querySelector('[data-plugin-id="address"]')).toBeNull()
    expect(dockEl().querySelector('[data-plugin-id="a"]')).not.toBeNull()
    expect(panel('address')).not.toBeNull()
    expect(panel('address')!.classList.contains('pf-plugin-panel--with-dock')).toBe(true)
    expect(panel('a')).toBeNull()
  })

  it('is not mounted when the plugin is disabled', () => {
    apply({
      enabled_plugins: ['a'],
      visible_plugins: ['address'],
      _plugins: [makePlugin('a'), addressPlugin()]
    })
    expect(panel('address')).toBeNull()
  })

  it('is left out of the on-screen plugin list sent to the Remote page', () => {
    apply({
      enabled_plugins: ['a', 'address'],
      visible_plugins: ['a', 'address'],
      _plugins: [makePlugin('a'), addressPlugin()]
    })
    expect(dock.onScreenPluginIds()).toEqual(['a'])
    expect(dock.followsDock('address')).toBe(true)
    expect(dock.followsDock('a')).toBe(false)
  })
})
