/**
 * Dock + visible-plugin rendering for the overlay shell (#739, item 10; #752
 * multi-widget).
 *
 * The dock is a row of plugin icons; tapping an icon toggles that plugin's
 * panel (an iframe loading the plugin's `entry_uri`) on screen — several
 * panels can be visible at once (#752). The visible plugins and per-plugin
 * config are sourced from the shell config the worker pushes via
 * `window.picframe.applyConfig`; each plugin carries an effective `layout`
 * (position/size/z-order) the shell applies per panel.
 */

import type {
  ContentOffset,
  CurrentMedia,
  DisplayRotationState,
  DockLayout,
  InputAction,
  MediaTypesChoice,
  OverlayAnchor,
  OverlayShellConfig,
  PluginEntry,
  PluginLayout
} from './types'
import { showsWithDock, WITH_DOCK_PANEL_CLASS } from './types'

export interface DockCallbacks {
  /** Fired when the user changes which plugins are expanded (or collapses all). */
  onVisiblePluginsChange: (pluginIds: string[]) => void
  /** Fired when the on-screen (runtime) visibility of expanded plugins changes
   * (#766) — an auto-hide fade, wake, media_change re-arm, or toggle that
   * mutated which expanded panels are actually shown (not `--idle`). Distinct
   * from `onVisiblePluginsChange` (the persisted config set): this carries the
   * transient on-screen set the dock already tracks via the `--active` icon
   * state, now mirrored to the Remote tab so its tile highlights stay in sync. */
  onOnScreenPluginsChange: (pluginIds: string[]) => void
  /** Emit a transport or danger-menu action to the worker bridge (#763).
   * The dock calls this for transport buttons (no confirmation) and after the
   * user confirms a danger-menu item (display off / restart / reboot / shutdown /
   * exit picframe). */
  onAction: (action: InputAction) => void
  /** The brightness slider: a level (0-1) to set, or null to ask for the
   * current one (answered through `Dock.applyBrightness`). */
  onBrightness: (value: number | null) => void
}

const DOCK_ID = 'pf-dock'
/** Prefix for per-plugin panel element ids: `pf-plugin-panel-<id>`. */
const PANEL_ID_PREFIX = 'pf-plugin-panel-'
const DANGER_DROPDOWN_ID = 'pf-danger-dropdown'
const CONFIRM_BACKDROP_ID = 'pf-confirm-backdrop'
const CONFIRM_MODAL_ID = 'pf-confirm-modal'
const TOOLTIP_ID = 'pf-dock-tooltip'
/** Hover delay (ms) before a dock-icon tooltip appears — long enough that a
 * quick pass does not flicker, short enough to feel responsive. */
const TOOLTIP_DELAY_MS = 600

/** Inline-SVG dock icons (transport + danger). Single-color, `stroke="currentColor"`,
 * sized in em by `.pf-dock-icon svg` / `.pf-danger-item svg` so they inherit the
 * dock/menu text color and render identically across platforms without an emoji
 * or symbol font (#783 follow-up). The plugin icons already do this via
 * `icon.svg`; these constants extend the same approach to the transport and
 * danger buttons, which previously used bare Unicode glyphs (⏮ ⏸ ▶ ⏭ ⏻ …) whose
 * rendering varied by platform font availability (color emoji on the Pi,
 * monochrome shapes on an Ubuntu VM). Mirrors the plugin `icon.svg` shell so
 * the existing `.pf-dock-icon svg` CSS rule sizes them. */
function svgIcon(inner: string): string {
  return (
    '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" ' +
    'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
    'stroke-linejoin="round">' +
    inner +
    '</svg>'
  )
}

const SVG_PREV = svgIcon(
  '<polygon points="19 20 9 12 19 4 19 20"/><line x1="5" y1="19" x2="5" y2="5"/>'
)
const SVG_PAUSE = svgIcon(
  '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>'
)
const SVG_PLAY = svgIcon('<polygon points="5 3 19 12 5 21 5 3"/>')
const SVG_NEXT = svgIcon(
  '<polygon points="5 4 15 12 5 20 5 4"/><line x1="19" y1="5" x2="19" y2="19"/>'
)
const SVG_POWER = svgIcon(
  '<path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/>'
)
const SVG_MOON = svgIcon('<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>')
const SVG_REFRESH = svgIcon(
  '<polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/>' +
    '<path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10"/><path d="M20.49 15a9 9 0 0 1-14.85 3.36L1 14"/>'
)
const SVG_ROTATE = svgIcon(
  '<polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>'
)
const SVG_LOGOUT = svgIcon(
  '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/>' +
    '<line x1="21" y1="12" x2="9" y2="12"/>'
)

const SVG_SUN = svgIcon(
  '<circle cx="12" cy="12" r="4"/><line x1="12" y1="2" x2="12" y2="4"/>' +
    '<line x1="12" y1="20" x2="12" y2="22"/><line x1="4.93" y1="4.93" x2="6.34" y2="6.34"/>' +
    '<line x1="17.66" y1="17.66" x2="19.07" y2="19.07"/><line x1="2" y1="12" x2="4" y2="12"/>' +
    '<line x1="20" y1="12" x2="22" y2="12"/><line x1="4.93" y1="19.07" x2="6.34" y2="17.66"/>' +
    '<line x1="17.66" y1="6.34" x2="19.07" y2="4.93"/>'
)
const SVG_TRASH = svgIcon(
  '<polyline points="3 6 5 6 21 6"/>' +
    '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>' +
    '<path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
)

/** Lowest level the dock's slider allows: 0 would turn the backlight off and
 * leave a dark screen with no visible way back. */
export const MIN_BRIGHTNESS_PERCENT = 5
/** At most one brightness change per this many ms while the slider is dragged. */
const BRIGHTNESS_SEND_INTERVAL_MS = 150

/** Orientation button icons: the screen shape the button switches to. */
const SVG_LANDSCAPE = svgIcon(
  '<rect x="2" y="6" width="20" height="12" rx="2"/><line x1="18" y1="10" x2="18" y2="14"/>'
)
const SVG_PORTRAIT = svgIcon(
  '<rect x="6" y="2" width="12" height="20" rx="2"/><line x1="10" y1="18" x2="14" y2="18"/>'
)

/** Media button icons: the kinds of media the slideshow shows now. */
const SVG_PHOTO = svgIcon(
  '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/>' +
    '<polyline points="21 15 16 10 5 21"/>'
)
const SVG_VIDEO = svgIcon(
  '<polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/>'
)
const SVG_PHOTO_VIDEO = svgIcon(
  '<rect x="2" y="7" width="15" height="15" rx="2"/><path d="M7 2h13a2 2 0 0 1 2 2v13"/>' +
    '<polygon points="8 11 13 14.5 8 18 8 11"/>'
)

/** One choice of the dock's media button: the action it sends and how the
 * button and its menu show it. */
export interface MediaTypesEntry {
  value: MediaTypesChoice
  action: InputAction
  label: string
  icon: string
}

export const MEDIA_TYPES_ENTRIES: readonly MediaTypesEntry[] = [
  { value: 'all', action: 'show_all', label: 'Photos and videos', icon: SVG_PHOTO_VIDEO },
  { value: 'images', action: 'show_images', label: 'Photos only', icon: SVG_PHOTO },
  { value: 'videos', action: 'show_videos', label: 'Videos only', icon: SVG_VIDEO }
]

function mediaTypesEntry(value: MediaTypesChoice): MediaTypesEntry {
  return MEDIA_TYPES_ENTRIES.find(entry => entry.value === value) ?? MEDIA_TYPES_ENTRIES[0]
}

function isMediaTypesChoice(value: unknown): value is MediaTypesChoice {
  return MEDIA_TYPES_ENTRIES.some(entry => entry.value === value)
}

/** One row of a dock dropdown menu (the System menu or the media menu). */
interface MenuItem {
  label: string
  icon: string
  /** `severe` items get the warm hover tint (reboot/shutdown/restart). */
  severe: boolean
  /** Set for a choice menu: the row is a `menuitemradio` showing whether it is
   * the current choice. Left out for a plain command row. */
  checked?: boolean
  onSelect: () => void
}

/** Build the confirm entry for the orientation button. The button offers the
 * orientation the picture is not in now; switching restarts Picframe, so it
 * is confirmed like the danger-menu actions. */
export function orientationEntry(state: DisplayRotationState): DangerEntry {
  const toLandscape = state.portrait
  return {
    action: 'rotate_display',
    label: toLandscape ? 'Switch to landscape' : 'Switch to portrait',
    icon: toLandscape ? SVG_LANDSCAPE : SVG_PORTRAIT,
    severe: true,
    confirmTitle: toLandscape ? 'Switch to landscape?' : 'Switch to portrait?',
    confirmMessage: 'Picframe will restart to turn the screen. This takes a few seconds.'
  }
}

/** Danger-menu entries (#763). Each item shows a confirm modal before firing
 * `onAction` — even display-off (reversible) goes through the dialog for a
 * consistent mental model, so a stray tap never powers anything down. */
export interface DangerEntry {
  action: InputAction
  label: string
  icon: string
  /** `severe` items get the warm hover tint (reboot/shutdown/restart). */
  severe: boolean
  confirmTitle: string
  confirmMessage: string
}

/** The dock's remove button: what is on screen goes to the recycle bin. */
export const TRASH_ENTRY: DangerEntry = {
  action: 'trash_current',
  label: 'Remove from frame',
  icon: SVG_TRASH,
  severe: true,
  confirmTitle: 'Remove this from the frame?',
  confirmMessage:
    'It moves to the recycle bin on the Media page, where it can be restored for 30 days.'
}

const DANGER_ENTRIES: DangerEntry[] = [
  {
    action: 'display_off',
    label: 'Display Off',
    icon: SVG_MOON,
    severe: false,
    confirmTitle: 'Turn the display off?',
    confirmMessage: 'The screen will power off until the next wake tap.'
  },
  {
    action: 'restart_service',
    label: 'Restart Picframe',
    icon: SVG_REFRESH,
    severe: true,
    confirmTitle: 'Restart the Picframe service?',
    confirmMessage: 'Picframe will restart. This takes a few seconds.'
  },
  {
    action: 'reboot_host',
    label: 'Reboot',
    icon: SVG_ROTATE,
    severe: true,
    confirmTitle: 'Reboot the host?',
    confirmMessage: 'The system will reboot. This takes about a minute.'
  },
  {
    action: 'shutdown_host',
    label: 'Shut Down',
    icon: SVG_POWER,
    severe: true,
    confirmTitle: 'Shut down the host?',
    confirmMessage: 'The system will power off completely.'
  },
  {
    action: 'stop',
    label: 'Exit Picframe',
    icon: SVG_LOGOUT,
    severe: true,
    confirmTitle: 'Exit Picframe?',
    confirmMessage: 'Picframe will quit. Restart the service to resume.'
  }
]

/** Default panel size when a layout omits width/height (matches the legacy
 * `#pf-plugin-panel` rule: min(38vw,480px) × min(46vh,360px)). */
const DEFAULT_PANEL_WIDTH = 'min(38vw, 480px)'
const DEFAULT_PANEL_HEIGHT = 'min(46vh, 360px)'

/** Engine `State` names the dock treats as "playing" for the two-state
 * Play/Pause toggle (#783). Matches the UI Remote tab's `isPlaying` set. */
const PLAYING_STATES = new Set(['PLAYING', 'TRANSITIONING', 'PREPARING_VIDEO'])

/** Engine `State` names that describe playback. The other states (SLEEPING,
 * CONFIG_CHANGED, STATS_UPDATED) are signals broadcast on the same `/ws/state`
 * channel and say nothing about whether the slideshow is running, so they must
 * not move the Play/Pause icon. Mirrors the renderer's `_PLAYBACK_STATES`. */
export const PLAYBACK_STATES: ReadonlySet<string> = new Set([
  'IDLE',
  'PLAYING',
  'PAUSED',
  'TRANSITIONING',
  'PREPARING_VIDEO',
  'ERROR'
])

/** Order-independent id-set equality for `emitOnScreen`'s diff guard (#766).
 * The on-screen set is a set (membership is all that matters), so a wake that
 * re-adds a plugin in a different dock position must not re-emit. */
function sameIdSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const set = new Set(a)
  for (const id of b) {
    if (!set.has(id)) return false
  }
  return true
}

export class Dock {
  private plugins: PluginEntry[] = []
  private enabledPlugins: string[] = []
  private visiblePlugins: string[] = []
  private pluginConfig: Record<string, Record<string, unknown>> = {}
  /** Per-edge content offset (px), shared by all plugins; forwarded to each
   * plugin iframe so it can pad its content from the matching panel edge. */
  private contentOffset: ContentOffset = { top: 0, bottom: 0, left: 0, right: 0 }
  /** Rotation state for the orientation button; null (or not available)
   * hides the button. */
  private displayRotation: DisplayRotationState | null = null
  /** Which kinds of media the slideshow shows, for the media button; null
   * (the worker sent no `media_types`) hides the button. */
  private mediaTypes: MediaTypesChoice | null = null
  /** Last brightness (0-1) the worker reported, or null when unknown. */
  private brightness: number | null = null
  /** The slider was moved since the popover opened, so a late answer to the
   * "what is the brightness" question must not pull it back. */
  private brightnessTouched = false
  private brightnessSentAt = 0
  private brightnessTimer: number | undefined
  /** Dock placement (#758): position/margin/idle_hide_seconds. Applied inline
   * to `#pf-dock` in `render()` (the `pf-anchor-*` classes hardcode 12px, so
   * the dock uses inline styles to keep `margin` configurable). */
  private dockLayout: DockLayout = {
    position: 'bottom-center',
    margin: 16,
    idle_hide_seconds: null
  }
  /** Latest media snapshot (#757). When a plugin iframe finishes loading we
   * forward this so a freshly auto-shown `media_change` plugin (whose iframe
   * was not yet present when the `picframe:media` message arrived) renders the
   * current photo instead of its placeholder. */
  private mediaProvider: (() => CurrentMedia | null) | null = null
  /** Cached per-plugin data (#761) so a freshly-loaded iframe (e.g. the clock
   * panel opened after the worker already pushed the live extra-text file)
   * receives the latest value on load, mirroring the media provider. */
  private pluginDataProvider: (() => Record<string, Record<string, unknown>> | null) | null = null
  private readonly root: HTMLElement
  /** Where `#pf-dock` (and the danger dropdown / confirm modal) are appended.
   * Hoisted out of {@link root} (`#pf-content`) into `#overlay-root` so the
   * dock sits above the veil and is never shadowed by a plugin panel's inline
   * z_order (#763). Plugin panels still live in {@link root}. */
  private readonly dockRoot: HTMLElement
  private readonly callbacks: DockCallbacks
  /** Whether a dock dropdown (System or media menu) is open (#763). */
  private menuOpen = false
  /** The dock button whose dropdown is open; refocused when it closes. */
  private menuTrigger: HTMLElement | null = null
  /** Last on-screen plugin set emitted via `onOnScreenPluginsChange` (#766).
   * `null` until the first emission so the dock reports its initial on-screen
   * state after the first render (already-connected browsers learn it then);
   * subsequent emissions are diff-guarded so auto-hide/wake fades that return
   * to the same set do not spam the runtime channel. */
  private lastEmittedOnScreen: string[] | null = null
  /** Bound outside-click handler for the danger dropdown (kept so it can be
   * detached after close). */
  private boundDangerOutside: ((e: PointerEvent) => void) | null = null
  /** Bound keydown handler for the open confirm modal (#763). */
  private boundConfirmKey: ((e: KeyboardEvent) => void) | null = null
  /** Bound capture-phase keydown handler for the open danger dropdown (#777):
   *  Escape closes + refocuses the trigger; Tab wraps within the menu; Arrow
   *  keys cycle items (consuming any bound prev/next arrow so the menu stays
   *  open while navigating). Mirrors the confirm modal's `boundConfirmKey`. */
  private boundDangerKey: ((e: KeyboardEvent) => void) | null = null
  /** Hover-tooltip controller: a single shared label element, shown after a
   * short delay when the mouse rests on a dock icon (transport buttons,
   * plugin icons, danger trigger). Mouse-only — touch/keyboard users already
   * get the icon `aria-label`, so the tooltip is a mouse convenience. */
  private tooltipEl: HTMLElement | null = null
  private tooltipTimer: number | null = null
  private tooltipTarget: HTMLElement | null = null
  /** Whether delegated pointer listeners have been attached to `#pf-dock`
   * (done once; the dock element persists across re-renders, so delegation
   * handles `render()`'s `replaceChildren` without re-wiring per element). */
  private tooltipDelegated = false
  /** Whether the delegated Tab-wrap focus trap has been attached to `#pf-dock`
   * (#777). Attached once like the tooltip delegation; the persistent dock
   * element means a single listener handles every rebuilt child set. */
  private tabTrapDelegated = false
  /** #781: leading dock sentinel — a hidden-but-focusable element inserted as
   * the first child of `#pf-dock` so backward Shift+Tab from the first dock
   * icon lands on the sentinel (still inside the webview) instead of escaping
   * to a native GTK widget. Built once and reused across re-renders (`render()`
   * re-inserts the same node via `replaceChildren`), so its `focusin` handler
   * is attached a single time. See {@link ensureDockSentinel}. */
  private _dockSentinel: HTMLElement | null = null
  /** Current playback state (#783): `true` while the engine reports a
   * playing-family state (PLAYING/TRANSITIONING/PREPARING_VIDEO). Drives the
   * two-state Play/Pause toggle button — the Pause SVG while playing, the Play
   * SVG while paused — so the dock reflects the same state as the UI
   * Remote tab. Defaults to playing so the icon is correct before the first
   * state push. */
  private playbackPlaying = true

  constructor(root: HTMLElement, dockRoot: HTMLElement, callbacks: DockCallbacks) {
    this.root = root
    this.dockRoot = dockRoot
    this.callbacks = callbacks
  }

  /** Provide a function returning the latest media so newly-loaded plugin
   * iframes receive it on load (#757). */
  setMediaProvider(provider: () => CurrentMedia | null): void {
    this.mediaProvider = provider
  }

  /** Provide a function returning cached per-plugin data so newly-loaded
   * plugin iframes receive the latest pushed values on load (#761). */
  setPluginDataProvider(provider: () => Record<string, Record<string, unknown>> | null): void {
    this.pluginDataProvider = provider
  }

  /** Apply a live playback state push (#783). The shell forwards the engine's
   * `State` enum name (e.g. "PLAYING"/"PAUSED") over the IPC bridge (and the
   * best-effort `/ws/state` `onState` path). The dock flips its toggle button
   * to the matching Play/Pause icon + label in place — without a full
   * `render()` rebuild — so the icon updates instantly and focus/timers are
   * not disturbed. Anything outside the playing family is treated as paused.
   * Returns the resolved boolean so the shell can react to play/pause
   * transitions (e.g. pinning the dock while paused). */
  setPlaybackState(state: string): boolean {
    const playing = PLAYING_STATES.has(state)
    if (playing === this.playbackPlaying) return playing
    this.playbackPlaying = playing
    this.updateToggleButton()
    return playing
  }

  /** Re-render the toggle button in place to match {@link playbackPlaying},
   * without a full `render()` rebuild (preserves focus + the dock-idle timer).
   * The icon is an inline SVG string, so it is set via `innerHTML` (replacing the
   * previous SVG) rather than `textContent`. */
  private updateToggleButton(): void {
    const btn = this.dockRoot.querySelector<HTMLButtonElement>(
      '.pf-dock-icon[data-dock-role="toggle"]'
    )
    if (!btn) return
    const { icon, label } = this.toggleAppearance()
    btn.innerHTML = icon
    btn.setAttribute('aria-label', label)
    btn.setAttribute('data-tooltip', label)
  }

  /** The Play/Pause icon (inline SVG) + label for the current
   * {@link playbackPlaying}. The SVGs are font-independent (single-color,
   * `stroke="currentColor"`) so the toggle renders identically on the Pi and an
   * Ubuntu VM, unlike the previous bare `⏸`/`▶` glyphs. */
  private toggleAppearance(): { icon: string; label: string } {
    return this.playbackPlaying
      ? { icon: SVG_PAUSE, label: 'Pause' }
      : { icon: SVG_PLAY, label: 'Play' }
  }

  /** Forward a `postMessage` to a single plugin's iframe (#761). Used to push
   * per-plugin data (e.g. the clock extra-text file contents) to the matching
   * plugin only, rather than broadcasting to every visible plugin. No-op when
   * the plugin panel/iframe is not currently mounted. */
  postToPlugin(pluginId: string, message: unknown): void {
    const panel = this.root.querySelector<HTMLElement>(`#${CSS.escape(PANEL_ID_PREFIX + pluginId)}`)
    const frame = panel?.querySelector<HTMLIFrameElement>('iframe')
    if (!frame?.contentWindow) return
    try {
      frame.contentWindow.postMessage(message, '*')
    } catch {
      /* cross-origin frames may reject postMessage; ignore */
    }
  }

  /** Return the id of the mounted plugin whose iframe window is `source`, or
   * `null`. The shell uses it to check which plugin posted a message before
   * acting on it. */
  pluginIdForWindow(source: MessageEventSource | null): string | null {
    if (!source) return null
    const frames = this.root.querySelectorAll<HTMLIFrameElement>(
      `[id^="${PANEL_ID_PREFIX}"] iframe`
    )
    for (const frame of Array.from(frames)) {
      if (frame.contentWindow === source) {
        const panel = frame.closest<HTMLElement>(`[id^="${PANEL_ID_PREFIX}"]`)
        return panel ? panel.id.slice(PANEL_ID_PREFIX.length) : null
      }
    }
    return null
  }

  /** Apply a full shell config (plugins + enabled/visible set + per-plugin config). */
  applyConfig(config: OverlayShellConfig): void {
    this.plugins = config._plugins ?? []
    this.enabledPlugins = config.enabled_plugins ?? []
    this.pluginConfig = config.plugin_config ?? {}
    this.contentOffset = config.content_offset ?? { top: 0, bottom: 0, left: 0, right: 0 }
    this.dockLayout = config.dock_layout ?? this.dockLayout
    this.displayRotation = config.display_rotation ?? null
    this.mediaTypes = isMediaTypesChoice(config.media_types) ? config.media_types : null
    this.visiblePlugins = this.resolveVisiblePlugins(config)
    this.render()
  }

  /** Return the effective dock placement (#758). */
  getDockLayout(): DockLayout {
    return this.dockLayout
  }

  /** Toggle a plugin in/out of the visible set (dock tap). */
  togglePlugin(pluginId: string): void {
    const next = this.visiblePlugins.includes(pluginId)
      ? this.visiblePlugins.filter(id => id !== pluginId)
      : [...this.visiblePlugins, pluginId]
    this.visiblePlugins = next
    this.render()
    this.callbacks.onVisiblePluginsChange(next)
  }

  /** Collapse every listed plugin that is visible, with one re-render and one
   * `onVisiblePluginsChange` (so one persist). No-op when none is visible. */
  hidePlugins(pluginIds: string[]): void {
    const next = this.visiblePlugins.filter(id => !pluginIds.includes(id))
    if (next.length === this.visiblePlugins.length) return
    this.visiblePlugins = next
    this.render()
    this.callbacks.onVisiblePluginsChange(next)
  }

  /** Ensure a plugin is expanded but held hidden (``--idle``) until a later
   * wake reveals it (#757). Used by the shell's ``media_change`` driver: the
   * panel is mounted immediately (so its iframe can load + receive the media
   * postMessage) but kept faded out, then the shell wakes it after the image
   * blend finishes. No-op for disabled/unknown plugins. Unlike
   * {@link togglePlugin} this does **not** fire ``onVisiblePluginsChange`` —
   * the shell owns the scheduled wake.
   *
   * #765: a plugin the user collapsed (removed from ``visiblePlugins`` via the
   * dock toggle, which now persists to ``overlay.visible_plugins``) stays
   * collapsed across photo changes — ``visiblePlugins`` is the single source
   * of truth, matching the remote-tab semantics. So a ``media_change`` plugin
   * auto-shows only while it remains opted-in there; collapsing it stops the
   * auto-show until the user expands it again. */
  showPluginIdle(pluginId: string): void {
    if (!this.isPluginEnabled(pluginId)) return
    if (!this.visiblePlugins.includes(pluginId)) return
    // The plugin is already opted-in (visible); re-arm the idle class so the
    // shell's scheduled wake fades it in after the image blend (#757).
    // #766: route through `setPluginIdle` so the dock icon de-activates too.
    this.setPluginIdle(pluginId, true)
  }

  /** Set a visible plugin's idle state on its panel **and** its dock icon
   * together (#766). When `idle` is true the panel fades out
   * (`pf-plugin-panel--idle`) and the icon loses `pf-dock-icon--active`; when
   * false the panel shows and the icon is highlighted. No-op when the panel
   * is not mounted (unknown/disabled/collapsed plugin). The shell's per-panel
   * idle timers and the `media_change` driver call this so the icon always
   * reflects the on-screen state rather than just the toggled-on config set. */
  setPluginIdle(pluginId: string, idle: boolean): void {
    const panel = this.root.querySelector<HTMLElement>(`#${CSS.escape(PANEL_ID_PREFIX + pluginId)}`)
    if (!panel) return
    if (idle) panel.classList.add('pf-plugin-panel--idle')
    else panel.classList.remove('pf-plugin-panel--idle')
    // The icon is `--active` when the plugin is opted-in *and* currently shown
    // (not idle). A collapsed plugin has no panel/icon here, so this only
    // governs the auto-hide highlight, not the on/off toggle.
    this.setIconActive(pluginId, !idle)
    // #766: an auto-hide fade (idle=true) or wake (idle=false) changed the
    // on-screen set — mirror it to the Remote tab. The dock icon already
    // reflects this via `setIconActive`; the runtime event keeps the web UI's
    // tile highlights in sync. `emitOnScreen` diff-guards so a no-op fade
    // (e.g. re-arming idle on an already-hidden panel) does not spam.
    this.emitOnScreen()
  }

  /** Toggle `pf-dock-icon--active` on the dock icon matching `pluginId`
   * (#766). Located via the `data-plugin-id` attribute set in `buildIcon` so a
   * re-render's rebuilt icon is always found. No-op when the icon is absent
   * (e.g. the plugin is disabled and not in the dock row). */
  private setIconActive(pluginId: string, active: boolean): void {
    const icon = this.dockRoot.querySelector<HTMLElement>(
      `#${DOCK_ID} .pf-dock-icon[data-plugin-id="${CSS.escape(pluginId)}"]`
    )
    icon?.classList.toggle('pf-dock-icon--active', active)
  }

  /** Reconcile each visible plugin's dock-icon `--active` state with its
   * panel's current `--idle` class after a `render()` (#766). `applyPanelLayout`
   * preserves `--idle` across re-renders (#767); a brand-new panel has none, so
   * its icon stays active (shown). Called once at the end of `render()` so the
   * rebuilt icons reflect reality rather than just the toggled-on set. */
  private syncIconStates(): void {
    for (const plugin of this.plugins.filter(p => this.enabledPlugins.includes(p.id))) {
      if (!this.visiblePlugins.includes(plugin.id)) continue
      const panel = this.root.querySelector<HTMLElement>(
        `#${CSS.escape(PANEL_ID_PREFIX + plugin.id)}`
      )
      const idle = panel?.classList.contains('pf-plugin-panel--idle') ?? false
      this.setIconActive(plugin.id, !idle)
    }
  }

  /** Whether a plugin's panel follows the dock instead of its own icon. */
  followsDock(id: string): boolean {
    const plugin = this.plugins.find(p => p.id === id)
    return !!plugin && showsWithDock(plugin)
  }

  /** Whether a plugin id is currently enabled (loaded/active). */
  isPluginEnabled(id: string | null | undefined): id is string {
    return !!id && this.enabledPlugins.includes(id)
  }

  /** The set of expanded plugins currently shown on screen (#766) — i.e. those
   * in `visiblePlugins` whose panel exists and is **not** auto-hidden
   * (no `pf-plugin-panel--idle`). Auto-hide is a client-side CSS fade, so this
   * is the runtime counterpart of the persisted `visiblePlugins` config set.
   * Order follows `visiblePlugins` for a stable, deterministic emission; the
   * set itself is unordered (membership is all that matters). */
  onScreenPluginIds(): string[] {
    return this.visiblePlugins.filter(id => {
      if (this.followsDock(id)) return false
      const panel = this.root.querySelector<HTMLElement>(`#${CSS.escape(PANEL_ID_PREFIX + id)}`)
      if (!panel) return false
      return !panel.classList.contains('pf-plugin-panel--idle')
    })
  }

  /** Diff-guarded emission of the on-screen set via
   * `onOnScreenPluginsChange` (#766). The first call (after boot) always fires
   * so already-connected browsers learn the initial on-screen state;
   * subsequent calls only fire when the set actually changed, so a re-render
   * or a no-op fade that leaves the on-screen set unchanged does not spam the
   * runtime channel. */
  private emitOnScreen(): void {
    const next = this.onScreenPluginIds()
    const last = this.lastEmittedOnScreen
    if (last !== null && sameIdSet(last, next)) return
    this.lastEmittedOnScreen = next
    this.callbacks.onOnScreenPluginsChange(next)
  }

  /**
   * Forward a `postMessage` to every currently expanded plugin's iframe. Used
   * to push live media/state (e.g. `{ type: 'picframe:media', media }`) from
   * the shell's `/ws/state` client into all visible plugins without each
   * plugin having to connect to the WebSocket itself.
   */
  postToVisiblePlugins(message: unknown): void {
    for (const id of this.visiblePlugins) {
      const panel = this.root.querySelector<HTMLElement>(`#${CSS.escape(PANEL_ID_PREFIX + id)}`)
      const frame = panel?.querySelector<HTMLIFrameElement>('iframe')
      if (!frame?.contentWindow) continue
      try {
        frame.contentWindow.postMessage(message, '*')
      } catch {
        /* cross-origin frames may reject postMessage; ignore */
      }
    }
  }

  private resolveVisiblePlugins(config: OverlayShellConfig): string[] {
    const requested = config.visible_plugins
    if (Array.isArray(requested)) {
      return requested.filter(id => this.isPluginEnabled(id))
    }
    // Legacy single-visible-plugin model (pre-#752 config): the worker
    // normalizer re-derived `visible_plugin` from `visible_plugins[0]`.
    const legacy = config.visible_plugin ?? null
    return legacy && this.isPluginEnabled(legacy) ? [legacy] : []
  }

  private render(): void {
    const enabled = this.plugins.filter(p => this.enabledPlugins.includes(p.id))
    // Close any open dropdown / confirm modal before re-rendering so a config
    // push never leaves a stale overlay pointing at removed DOM (#763).
    this.closeMenu()
    this.closeConfirm()
    // A re-render replaces every dock icon (replaceChildren below); drop any
    // showing tooltip so it does not float over the rebuilt dock.
    this.hideTooltip()

    let dock = this.dockRoot.querySelector<HTMLElement>(`#${DOCK_ID}`)
    if (!dock) {
      dock = document.createElement('div')
      dock.id = DOCK_ID
      dock.className = 'pf-dock'
      this.dockRoot.appendChild(dock)
    }
    this.applyDockPlacement(dock, this.dockLayout)
    // Attach delegated hover-tooltip listeners once (the dock element persists
    // across re-renders; delegation picks up the rebuilt children automatically).
    this.attachTooltipDelegation(dock)
    // #777: attach the delegated Tab-wrap focus trap once (same persistence
    // rationale as the tooltip delegation).
    this.attachTabTrap(dock)

    // Dock contents (#763): transport buttons | divider | plugin icons |
    // divider | danger menu. Transport + danger live in the dock so they
    // share its auto-hide + z-order hoist; plugin icons follow when present.
    // The transport row is prev/toggle/next only — there is no "stop" button:
    // the dock auto-hides on idle, and tearing down playback / powering down
    // belongs in the danger menu (Power dropdown).
    const children: HTMLElement[] = [
      this.buildTransportButton('prev', SVG_PREV, 'Previous'),
      this.buildTransportButton(
        'toggle',
        this.toggleAppearance().icon,
        this.toggleAppearance().label
      ),
      this.buildTransportButton('next', SVG_NEXT, 'Next')
    ]
    // The media button sits with the playback controls: it chooses what the
    // slideshow plays (photos, videos or both).
    if (this.mediaTypes !== null) {
      children.push(this.buildMediaTypesButton(this.mediaTypes))
    }
    children.push(this.buildConfirmButton(TRASH_ENTRY))
    // Panels that follow the dock have no icon of their own.
    const withIcons = enabled.filter(p => !showsWithDock(p))
    if (withIcons.length > 0) {
      children.push(this.buildDivider())
      children.push(...withIcons.map(p => this.buildIcon(p)))
    }
    children.push(this.buildDivider())
    children.push(this.buildBrightnessButton())
    // The orientation button sits with the system controls; it is shown only
    // when the worker found an output it can rotate.
    if (this.displayRotation?.available) {
      children.push(this.buildOrientationButton(this.displayRotation))
    }
    children.push(this.buildDangerButton())
    // #777: snapshot the focused dock button's identity before the rebuild so
    // focus can be restored to the rebuilt equivalent (replaceChildren drops
    // the old node and focus would otherwise fall to <body>, silencing the
    // window-level InputRouter shortcuts).
    const focusIdentity = this.captureDockFocus(dock)
    // #781: insert the leading sentinel as the first dock child so backward
    // Shift+Tab from the first icon lands inside the webview (on the sentinel)
    // instead of escaping to a native GTK widget; the sentinel redirects to
    // the last icon. Built once and reused across re-renders.
    children.unshift(this.ensureDockSentinel())
    dock.replaceChildren(...children)

    // Render one panel per visible plugin, ordered by layout z_order (stable
    // for equal z so manifest/dock order wins), each positioned by its anchor.
    const visible = enabled
      .filter(p => showsWithDock(p) || this.visiblePlugins.includes(p.id))
      .sort((a, b) => this.layoutOf(a).z_order - this.layoutOf(b).z_order)
    const seen = new Set<string>()
    for (const plugin of visible) {
      seen.add(plugin.id)
      this.renderPanel(plugin)
    }
    // Remove panels for plugins no longer visible.
    this.root
      .querySelectorAll<HTMLElement>(`[id^="${CSS.escape(PANEL_ID_PREFIX)}"]`)
      .forEach(panel => {
        const id = panel.id.slice(PANEL_ID_PREFIX.length)
        if (!seen.has(id)) panel.remove()
      })
    // #766: the dock icons were just rebuilt; reconcile their `--active` state
    // with the panels' current `--idle` classes (preserved by
    // `applyPanelLayout`, #767) so an auto-hidden plugin's icon is not
    // highlighted while its panel is faded out.
    this.syncIconStates()
    // #766: a toggle or config apply may have mounted/removed panels (changing
    // the on-screen set) — mirror it to the Remote tab. Runs after
    // `syncIconStates` so the on-screen set reflects the rebuilt panels.
    this.emitOnScreen()
    // #777: restore focus to the rebuilt button matching the pre-render
    // identity so a config push (Remote/Appearance) or dock toggle does not
    // strand focus on a removed node.
    this.restoreDockFocus(dock, focusIdentity)
  }

  private renderPanel(plugin: PluginEntry): void {
    const layout = this.layoutOf(plugin)
    const panelId = PANEL_ID_PREFIX + plugin.id
    let panel = this.root.querySelector<HTMLElement>(`#${CSS.escape(panelId)}`)
    if (!panel) {
      panel = document.createElement('div')
      panel.id = panelId
      panel.className = 'pf-plugin-panel'
      this.root.appendChild(panel)
    }
    this.applyPanelLayout(panel, plugin, layout)
    panel.replaceChildren(this.buildFrame(plugin, layout))
  }

  /** Apply the dock placement (9-anchor + margin) inline to `#pf-dock` (#758).
   *
   * The `pf-anchor-*` classes hardcode a 12px edge margin, so the dock uses
   * inline styles to keep `margin` configurable. Center/middle anchors combine
   * the 50% offset with a `translate` transform so the dock stays centered
   * while the margin offsets it from the chosen edge. */
  private applyDockPlacement(dock: HTMLElement, layout: DockLayout): void {
    const m = `${layout.margin}px`
    dock.style.top = ''
    dock.style.bottom = ''
    dock.style.left = ''
    dock.style.right = ''
    dock.style.transform = ''
    const [v, h] = layout.position.split('-') as [
      'top' | 'middle' | 'bottom',
      'left' | 'center' | 'right'
    ]
    const translate: string[] = []
    if (v === 'top') {
      dock.style.top = m
    } else if (v === 'bottom') {
      dock.style.bottom = m
    } else {
      dock.style.top = '50%'
      translate.push('translateY(-50%)')
    }
    if (h === 'left') {
      dock.style.left = m
    } else if (h === 'right') {
      dock.style.right = m
    } else {
      dock.style.left = '50%'
      translate.push('translateX(-50%)')
    }
    if (translate.length) dock.style.transform = translate.join(' ')
  }

  /** Apply the effective layout to a panel element (anchor class + size/z).
   *
   * Scale mode (plugin has a manifest `size`): the panel is sized to
   * `design × scale` so its aspect matches the widget exactly — no contain-fit
   * background gaps. The iframe is then laid out at the design size and zoomed
   * with `transform: scale(scale)` (see `buildFrame`).
   *
   * Fill mode (no `size`): `width`/`height` size the panel (or the CSS default);
   * the iframe fills it 100% × 100%. */
  private applyPanelLayout(panel: HTMLElement, plugin: PluginEntry, layout: PluginLayout): void {
    // #767: preserve the idle class across re-renders. `render()` reuses an
    // existing panel element (looked up by id) but resetting `className` here
    // would wipe `pf-plugin-panel--idle` that shell.ts armed via
    // `showPluginIdle` / the per-panel idle timers — revealing an auto-hidden
    // sibling when an unrelated plugin is toggled. Capture + re-apply so a
    // re-render never changes a panel's idle state. `applyConfig` is unaffected
    // by this preservation: it is followed by `wake(true, true, false)` (#773)
    // which skips already-`--idle` panels (leaving them hidden) and only
    // reveals + re-arms panels that are currently shown or freshly mounted,
    // and a brand-new panel has no `--idle` class to preserve.
    const wasIdle = panel.classList.contains('pf-plugin-panel--idle')
    panel.className = `pf-plugin-panel pf-anchor-${layout.position}`
    if (showsWithDock(plugin)) panel.classList.add(WITH_DOCK_PANEL_CLASS)
    else if (wasIdle) panel.classList.add('pf-plugin-panel--idle')
    panel.style.zIndex = String(layout.z_order)
    const design = plugin.size
    if (design) {
      // Scale mode (#752): the shell panel is transparent so the photo shows
      // through everywhere except behind the plugin content. Each plugin
      // paints its own readability background on its content container, which
      // scales with `transform: scale()` exactly like the rest of the widget.
      panel.classList.add('pf-plugin-panel--scale')
      const scale = layout.scale ?? 1
      panel.style.width = `${Math.round(design.w * scale)}px`
      panel.style.height = `${Math.round(design.h * scale)}px`
    } else {
      panel.style.width = layout.width != null ? `${layout.width}px` : DEFAULT_PANEL_WIDTH
      panel.style.height = layout.height != null ? `${layout.height}px` : DEFAULT_PANEL_HEIGHT
    }
  }

  private layoutOf(plugin: PluginEntry): PluginLayout {
    return (
      plugin.layout ?? {
        position: (plugin.position as OverlayAnchor) ?? 'top-right',
        width: null,
        height: null,
        scale: null,
        display_mode: plugin.default_display_mode ?? 'auto_hide',
        idle_hide_seconds: null,
        z_order: 0
      }
    )
  }

  private buildIcon(plugin: PluginEntry): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon'
    // #766: tag the icon with its plugin id so `setIconActive`/`syncIconStates`
    // can locate the rebuilt icon after a re-render and keep its `--active`
    // state in sync with the panel's on-screen (idle) state.
    btn.setAttribute('data-plugin-id', plugin.id)
    if (this.visiblePlugins.includes(plugin.id)) btn.classList.add('pf-dock-icon--active')
    btn.setAttribute('aria-label', plugin.name || plugin.id)
    // The hover tooltip shows the plugin's display name (same as the
    // aria-label) so a mouse user can identify an icon-only plugin.
    btn.setAttribute('data-tooltip', plugin.name || plugin.id)
    // Prefer the plugin's inline SVG (crisp, theme-aware via currentColor,
    // font-independent). Fall back to the emoji `icon` field when no SVG is
    // shipped. Only inline markup that looks like an <svg> root so a stray
    // string can never inject arbitrary HTML into the dock button.
    const svg = plugin.icon_svg?.trimStart()
    if (svg && svg.startsWith('<svg')) {
      btn.innerHTML = svg
    } else {
      btn.textContent = plugin.icon || '◆'
    }
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.togglePlugin(plugin.id)
    })
    return btn
  }

  /** Build a transport button (prev/next/toggle/hide) that emits its action
   * immediately on click — no confirmation (#763). */
  private buildTransportButton(action: InputAction, icon: string, label: string): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon'
    // #777: tag the transport button with its action so `restoreDockFocus` can
    // relocate the rebuilt equivalent after a re-render (plugin icons use
    // `data-plugin-id`; transport buttons have no plugin id).
    btn.setAttribute('data-dock-role', String(action))
    btn.setAttribute('aria-label', label)
    btn.setAttribute('data-tooltip', label)
    // Inline SVG (font-independent, theme-aware via currentColor) like the
    // plugin icons; fall back to `textContent` for any non-SVG icon string so
    // future text glyphs still work.
    if (icon.startsWith('<svg')) {
      btn.innerHTML = icon
    } else {
      btn.textContent = icon
    }
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.callbacks.onAction(action)
    })
    return btn
  }

  /** Build the portrait/landscape button. It opens a confirm dialog because
   * switching restarts Picframe (the screen goes blank for a few seconds). */
  private buildOrientationButton(state: DisplayRotationState): HTMLElement {
    const entry = orientationEntry(state)
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon'
    btn.setAttribute('data-dock-role', 'rotate_display')
    btn.setAttribute('aria-label', entry.label)
    btn.setAttribute('data-tooltip', entry.label)
    btn.innerHTML = entry.icon
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.openConfirm(entry)
    })
    return btn
  }

  /** Build a button that opens the confirm dialog for `entry`. */
  private buildConfirmButton(entry: DangerEntry): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon'
    btn.setAttribute('data-dock-role', String(entry.action))
    btn.setAttribute('aria-label', entry.label)
    btn.setAttribute('data-tooltip', entry.label)
    btn.innerHTML = entry.icon
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.openConfirm(entry)
    })
    return btn
  }

  /** Build the brightness button: a tap opens a slider under it. */
  private buildBrightnessButton(): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon'
    btn.setAttribute('data-dock-role', 'brightness')
    btn.setAttribute('aria-label', 'Brightness')
    btn.setAttribute('data-tooltip', 'Brightness')
    btn.setAttribute('aria-haspopup', 'dialog')
    btn.setAttribute('aria-expanded', 'false')
    btn.innerHTML = SVG_SUN
    btn.addEventListener('click', e => {
      e.stopPropagation()
      if (this.menuOpen && this.menuTrigger === btn) {
        this.closeMenu()
        return
      }
      this.openBrightness(btn)
    })
    return btn
  }

  /** The worker's answer to "what is the brightness": move the slider to it
   * unless the user has already started moving it. */
  applyBrightness(value: number | null): void {
    this.brightness = typeof value === 'number' && Number.isFinite(value) ? value : null
    if (this.brightnessTouched || this.brightness === null) return
    const slider = this.dockRoot.querySelector<HTMLInputElement>('.pf-brightness__slider')
    if (slider) this.showBrightness(slider, brightnessPercent(this.brightness))
  }

  private showBrightness(slider: HTMLInputElement, percent: number): void {
    slider.value = String(percent)
    const label = this.dockRoot.querySelector<HTMLElement>('.pf-brightness__value')
    if (label) label.textContent = `${percent}%`
  }

  /** Send the slider's level now, or once the send interval has passed, so a
   * drag never queues more brightness changes than the display can apply. */
  private sendBrightnessThrottled(percent: number, final: boolean): void {
    window.clearTimeout(this.brightnessTimer)
    const send = () => {
      this.brightnessSentAt = Date.now()
      this.brightness = percent / 100
      this.callbacks.onBrightness(percent / 100)
    }
    const wait = BRIGHTNESS_SEND_INTERVAL_MS - (Date.now() - this.brightnessSentAt)
    if (final || wait <= 0) {
      send()
    } else {
      this.brightnessTimer = window.setTimeout(send, wait)
    }
  }

  /** Open the brightness slider anchored to its dock button. It shares the
   * dropdown slot with the dock menus, so opening one closes the other. */
  private openBrightness(trigger: HTMLElement): void {
    this.closeMenu(false)
    this.menuOpen = true
    this.menuTrigger = trigger
    this.brightnessTouched = false
    trigger.setAttribute('aria-expanded', 'true')
    const popover = document.createElement('div')
    popover.id = DANGER_DROPDOWN_ID
    popover.className = 'pf-brightness'
    popover.setAttribute('role', 'dialog')
    popover.setAttribute('aria-label', 'Brightness')
    const header = document.createElement('div')
    header.className = 'pf-brightness__header'
    const title = document.createElement('span')
    title.textContent = 'Brightness'
    const value = document.createElement('span')
    value.className = 'pf-brightness__value'
    value.textContent = this.brightness === null ? '' : `${brightnessPercent(this.brightness)}%`
    header.append(title, value)
    const slider = document.createElement('input')
    slider.type = 'range'
    slider.className = 'pf-brightness__slider'
    slider.min = String(MIN_BRIGHTNESS_PERCENT)
    slider.max = '100'
    slider.step = '1'
    slider.value = String(this.brightness === null ? 100 : brightnessPercent(this.brightness))
    slider.setAttribute('aria-label', 'Brightness')
    slider.addEventListener('input', () => {
      this.brightnessTouched = true
      const percent = Number(slider.value)
      value.textContent = `${percent}%`
      this.sendBrightnessThrottled(percent, false)
    })
    slider.addEventListener('change', () => {
      this.brightnessTouched = true
      this.sendBrightnessThrottled(Number(slider.value), true)
    })
    popover.append(header, slider)
    this.dockRoot.appendChild(popover)
    this.placeDropdown(popover, trigger)
    this.boundDangerOutside = (ev: PointerEvent) => {
      const target = ev.target as Node | null
      if (target && !popover.contains(target) && !trigger.contains(target)) {
        this.closeMenu()
      }
    }
    window.setTimeout(() => {
      if (this.boundDangerOutside) {
        this.dockRoot.addEventListener('pointerdown', this.boundDangerOutside)
      }
    }, 0)
    // Arrow keys move the slider, so they must not also reach the keyboard
    // shortcuts (left/right skip photos). Escape closes; Tab stays put.
    this.boundDangerKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopImmediatePropagation()
        e.preventDefault()
        this.closeMenu()
        return
      }
      if (e.key === 'Tab') {
        e.preventDefault()
        slider.focus()
        return
      }
      if (
        [
          'ArrowLeft',
          'ArrowRight',
          'ArrowUp',
          'ArrowDown',
          'Home',
          'End',
          'PageUp',
          'PageDown'
        ].includes(e.key)
      ) {
        e.stopImmediatePropagation()
      }
    }
    window.addEventListener('keydown', this.boundDangerKey, true)
    slider.focus()
    // Ask for the real level; `applyBrightness` moves the slider to it.
    this.callbacks.onBrightness(null)
  }

  /** Place a dropdown under its trigger, kept on screen and flipped above
   * the trigger when there is no room below. */
  private placeDropdown(dropdown: HTMLElement, trigger: HTMLElement): void {
    const rect = trigger.getBoundingClientRect()
    const dw = dropdown.offsetWidth
    const dh = dropdown.offsetHeight
    let left = rect.left + rect.width / 2 - dw / 2
    let top = rect.bottom + 8
    left = Math.max(8, Math.min(left, window.innerWidth - dw - 8))
    if (top + dh > window.innerHeight - 8) top = rect.top - dh - 8
    dropdown.style.left = `${left}px`
    dropdown.style.top = `${top}px`
  }

  /** Build a vertical divider separating dock groups (#763). */
  private buildDivider(): HTMLElement {
    const div = document.createElement('span')
    div.className = 'pf-dock-divider'
    div.setAttribute('aria-hidden', 'true')
    return div
  }

  /** Build the danger-menu trigger button (power icon). Toggles the
   * dropdown (#763). */
  private buildDangerButton(): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon pf-dock-danger'
    btn.setAttribute('data-dock-role', 'danger')
    btn.setAttribute('aria-label', 'System')
    btn.setAttribute('data-tooltip', 'System')
    btn.setAttribute('aria-haspopup', 'menu')
    btn.setAttribute('aria-expanded', String(this.menuOpen))
    btn.innerHTML = SVG_POWER
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.toggleMenu(btn, () => this.dangerMenuItems())
    })
    return btn
  }

  /** The System menu rows: each opens a confirm dialog before its action. */
  private dangerMenuItems(): MenuItem[] {
    return DANGER_ENTRIES.map(entry => ({
      label: entry.label,
      icon: entry.icon,
      severe: entry.severe,
      onSelect: () => this.openConfirm(entry)
    }))
  }

  /** Build the media button: its icon shows the current choice, and a tap
   * opens a three-row menu (Photos and videos / Photos only / Videos only).
   * No confirm: the change is harmless and easy to undo. */
  private buildMediaTypesButton(current: MediaTypesChoice): HTMLElement {
    const btn = document.createElement('button')
    btn.type = 'button'
    btn.className = 'pf-dock-icon pf-dock-media'
    btn.setAttribute('data-dock-role', 'media_types')
    btn.setAttribute('aria-haspopup', 'menu')
    btn.setAttribute('aria-expanded', 'false')
    this.paintMediaTypesButton(btn, current)
    btn.addEventListener('click', e => {
      e.stopPropagation()
      this.toggleMenu(btn, () => this.mediaTypesMenuItems())
    })
    return btn
  }

  private paintMediaTypesButton(btn: HTMLElement, current: MediaTypesChoice): void {
    const entry = mediaTypesEntry(current)
    const label = `Showing: ${entry.label}`
    btn.innerHTML = entry.icon
    btn.setAttribute('aria-label', label)
    btn.setAttribute('data-tooltip', label)
    btn.setAttribute('data-media-types', entry.value)
  }

  /** The media menu rows, with the current choice checked. */
  private mediaTypesMenuItems(): MenuItem[] {
    return MEDIA_TYPES_ENTRIES.map(entry => ({
      label: entry.label,
      icon: entry.icon,
      severe: false,
      checked: entry.value === this.mediaTypes,
      onSelect: () => this.chooseMediaTypes(entry)
    }))
  }

  /** Send a media choice and show it on the button straight away. The worker
   * confirms it with a config push once Picframe has stored it. */
  private chooseMediaTypes(entry: MediaTypesEntry): void {
    if (entry.value === this.mediaTypes) return
    this.mediaTypes = entry.value
    const btn = this.dockRoot.querySelector<HTMLElement>(
      '.pf-dock-icon[data-dock-role="media_types"]'
    )
    if (btn) this.paintMediaTypesButton(btn, entry.value)
    this.callbacks.onAction(entry.action)
  }

  /** Open `trigger`'s menu, or close it when that menu is already open. A tap
   * on a different dock menu button swaps menus. */
  private toggleMenu(trigger: HTMLElement, items: () => MenuItem[]): void {
    if (this.menuOpen && this.menuTrigger === trigger) {
      this.closeMenu()
      return
    }
    this.openMenu(trigger, items())
  }

  /** Open a dock dropdown anchored below its trigger button (#763): the
   * System menu or the media menu. On open, focus jumps to the checked row (a
   * choice menu) or the first row, and a capture-phase key handler traps
   * Tab/Arrows within the menu and closes on Escape (#777), mirroring the
   * confirm modal. */
  private openMenu(triggerBtn: HTMLElement, menuItems: MenuItem[]): void {
    this.closeMenu(false)
    this.menuOpen = true
    this.menuTrigger = triggerBtn
    triggerBtn.setAttribute('aria-expanded', 'true')
    const dropdown = document.createElement('div')
    dropdown.id = DANGER_DROPDOWN_ID
    dropdown.setAttribute('role', 'menu')
    const label = triggerBtn.getAttribute('data-tooltip')
    if (label) dropdown.setAttribute('aria-label', label)
    let focusTarget: HTMLButtonElement | null = null
    for (const entry of menuItems) {
      const item = document.createElement('button')
      item.type = 'button'
      item.className = 'pf-danger-item' + (entry.severe ? ' pf-danger-item--severe' : '')
      if (entry.checked === undefined) {
        item.setAttribute('role', 'menuitem')
      } else {
        item.setAttribute('role', 'menuitemradio')
        item.setAttribute('aria-checked', String(entry.checked))
        if (entry.checked) {
          item.classList.add('pf-danger-item--checked')
          focusTarget = item
        }
      }
      const iconSpan = document.createElement('span')
      iconSpan.setAttribute('aria-hidden', 'true')
      iconSpan.innerHTML = entry.icon
      const labelSpan = document.createElement('span')
      labelSpan.textContent = entry.label
      item.append(iconSpan, labelSpan)
      item.addEventListener('click', ev => {
        ev.stopPropagation()
        this.closeMenu()
        entry.onSelect()
      })
      dropdown.appendChild(item)
    }
    // #781: Leading dropdown sentinel — same root cause as the dock sentinel.
    // WebKitGTK's backward Shift+Tab is a native GTK focus traversal that runs
    // after the DOM keydown handlers and is not cancelable by preventDefault().
    // The previous DOM focusable before the dropdown's first item is the danger
    // trigger button (the last #pf-dock child preceding the dropdown), so the
    // native move escapes the menu to the trigger (menu stays open, focus
    // stranded). The sentinel is the dropdown's first child so backward
    // Shift+Tab lands on it (still inside the menu); its focusin handler wraps
    // to the last item. The keydown Shift+Tab branch below stays as jsdom-only
    // redundancy. NOT display:none — must stay focusable.
    const sentinel = document.createElement('div')
    sentinel.className = 'pf-dropdown-sentinel'
    sentinel.setAttribute('tabindex', '0')
    sentinel.setAttribute('aria-hidden', 'true')
    sentinel.addEventListener('focusin', (e: FocusEvent) => {
      const items = Array.from(dropdown.querySelectorAll<HTMLButtonElement>('.pf-danger-item'))
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      // Backward Shift+Tab from the first item lands here (the sentinel is the
      // previous DOM focusable) — wrap to the last. Any other entry (forward
      // from the trigger, or a stray programmatic focus) goes to the first.
      if (e.relatedTarget === first) last.focus()
      else first.focus()
    })
    dropdown.insertBefore(sentinel, dropdown.firstChild)
    this.dockRoot.appendChild(dropdown)
    this.placeDropdown(dropdown, triggerBtn)
    this.boundDangerOutside = (ev: PointerEvent) => {
      const target = ev.target as Node | null
      if (target && !dropdown.contains(target) && !triggerBtn.contains(target)) {
        this.closeMenu()
      }
    }
    window.setTimeout(() => {
      if (this.boundDangerOutside) {
        this.dockRoot.addEventListener('pointerdown', this.boundDangerOutside)
      }
    }, 0)

    // #777: Modal-style focus scope — focus the first item on open (keyboard
    // lands in the menu immediately, like the confirm modal's Cancel button)
    // and attach a capture-phase key handler that traps Tab within the menu,
    // cycles items with Arrow keys, and closes on Escape. The dropdown is a
    // sibling of #pf-dock (not a child), so the dock's Tab trap can't reach it.
    const items = Array.from(dropdown.querySelectorAll<HTMLButtonElement>('.pf-danger-item'))
    this.boundDangerKey = (e: KeyboardEvent) => {
      if (items.length === 0) return
      const first = items[0]
      const last = items[items.length - 1]
      const active = document.activeElement
      if (e.key === 'Escape') {
        e.stopImmediatePropagation()
        e.preventDefault()
        this.closeMenu()
        return
      }
      if (e.key === 'Tab') {
        // Wrap at the edges only; middle items move natively to the next item.
        if (e.shiftKey) {
          if (active === first) {
            e.preventDefault()
            last.focus()
          }
        } else if (active === last) {
          e.preventDefault()
          first.focus()
        }
        return
      }
      if (e.key === 'ArrowDown') {
        e.stopImmediatePropagation()
        e.preventDefault()
        const idx = items.indexOf(active as HTMLButtonElement)
        items[idx === -1 ? 0 : (idx + 1) % items.length].focus()
        return
      }
      if (e.key === 'ArrowUp') {
        e.stopImmediatePropagation()
        e.preventDefault()
        const idx = items.indexOf(active as HTMLButtonElement)
        items[idx === -1 ? items.length - 1 : (idx - 1 + items.length) % items.length].focus()
        return
      }
      if (e.key === 'Home') {
        e.stopImmediatePropagation()
        e.preventDefault()
        first.focus()
        return
      }
      if (e.key === 'End') {
        e.stopImmediatePropagation()
        e.preventDefault()
        last.focus()
        return
      }
    }
    window.addEventListener('keydown', this.boundDangerKey, true)
    ;(focusTarget ?? items[0])?.focus()
  }

  /** Close and detach the open dock dropdown (#763). Removes the capture-phase
   * key handler and refocuses the trigger so the keyboard user isn't stranded
   * on `<body>` after the focused menu item is removed from the DOM (#777).
   * `refocus` is false when another menu is about to open in its place. */
  private closeMenu(refocus = true): void {
    const wasOpen = this.menuOpen
    if (this.boundDangerKey) {
      window.removeEventListener('keydown', this.boundDangerKey, true)
      this.boundDangerKey = null
    }
    if (this.boundDangerOutside) {
      this.dockRoot.removeEventListener('pointerdown', this.boundDangerOutside)
      this.boundDangerOutside = null
    }
    this.dockRoot.querySelector(`#${DANGER_DROPDOWN_ID}`)?.remove()
    window.clearTimeout(this.brightnessTimer)
    this.menuOpen = false
    const trigger = this.menuTrigger
    this.menuTrigger = null
    trigger?.setAttribute('aria-expanded', 'false')
    // #777: Only refocus when the dropdown was actually open — render() calls
    // this defensively (the menu may not be open) and an unconditional focus
    // here would steal focus from the dock button the user had focused,
    // breaking the focus-restoration snapshot taken right after.
    if (wasOpen && refocus && trigger?.isConnected) trigger.focus()
  }

  /** Open a confirm modal for a danger entry (#763). Cancel closes the modal;
   * Confirm fires `onAction` then closes. Escape closes the modal and stops
   * propagation so the global InputRouter Escape→hide does not also fire. */
  private openConfirm(entry: DangerEntry): void {
    this.closeConfirm()
    const backdrop = document.createElement('div')
    backdrop.id = CONFIRM_BACKDROP_ID
    const modal = document.createElement('div')
    modal.id = CONFIRM_MODAL_ID
    modal.setAttribute('role', 'alertdialog')
    modal.setAttribute('aria-modal', 'true')
    modal.setAttribute('aria-labelledby', 'pf-confirm-title')
    modal.setAttribute('aria-describedby', 'pf-confirm-msg')
    const title = document.createElement('h2')
    title.id = 'pf-confirm-title'
    title.textContent = entry.confirmTitle
    const msg = document.createElement('p')
    msg.id = 'pf-confirm-msg'
    msg.textContent = entry.confirmMessage
    const actions = document.createElement('div')
    actions.className = 'pf-confirm-actions'
    const cancel = document.createElement('button')
    cancel.type = 'button'
    cancel.className = 'pf-confirm-btn pf-confirm-cancel'
    cancel.textContent = 'Cancel'
    const ok = document.createElement('button')
    ok.type = 'button'
    ok.className = 'pf-confirm-btn pf-confirm-ok'
    ok.textContent = 'Confirm'
    actions.append(cancel, ok)
    modal.append(title, msg, actions)
    // #781: Leading modal sentinel — same native-Shift+Tab root cause as the
    // dock/dropdown sentinels. The modal's first focusable is Cancel; backward
    // Shift+Tab from Cancel would escape out of the modal to whatever precedes
    // the backdrop in the DOM. The sentinel is the modal's first child so
    // backward Shift+Tab lands on it (still inside the modal); its focusin
    // handler wraps Cancel→Confirm. The keydown Tab branch below stays as
    // jsdom-only redundancy. NOT display:none — must stay focusable.
    const sentinel = document.createElement('div')
    sentinel.className = 'pf-modal-sentinel'
    sentinel.setAttribute('tabindex', '0')
    sentinel.setAttribute('aria-hidden', 'true')
    sentinel.addEventListener('focusin', (e: FocusEvent) => {
      const btns = Array.from(modal.querySelectorAll<HTMLButtonElement>('.pf-confirm-btn'))
      if (btns.length === 0) return
      const first = btns[0]
      const last = btns[btns.length - 1]
      // Backward Shift+Tab from the first button (Cancel) lands here — wrap to
      // the last (Confirm). Any other entry goes to the first (Cancel).
      if (e.relatedTarget === first) last.focus()
      else first.focus()
    })
    modal.insertBefore(sentinel, modal.firstChild)
    backdrop.appendChild(modal)
    this.dockRoot.appendChild(backdrop)

    const dismiss = (): void => this.closeConfirm()
    cancel.addEventListener('click', e => {
      e.stopPropagation()
      dismiss()
    })
    ok.addEventListener('click', e => {
      e.stopPropagation()
      this.closeConfirm()
      this.callbacks.onAction(entry.action)
    })
    backdrop.addEventListener('pointerdown', e => {
      if (e.target === backdrop) {
        e.stopPropagation()
        dismiss()
      }
    })

    // Escape closes the modal (stops the global hide handler); Enter activates
    // the focused button; Tab is trapped between Cancel and Confirm. Focus
    // Cancel on open so the destructive action is never the default. Capture
    // phase runs before the window-level InputRouter keydown.
    this.boundConfirmKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopImmediatePropagation()
        e.preventDefault()
        dismiss()
        return
      }
      if (e.key === 'Enter') {
        e.stopImmediatePropagation()
        e.preventDefault()
        if (document.activeElement === ok) {
          this.closeConfirm()
          this.callbacks.onAction(entry.action)
        } else {
          dismiss()
        }
        return
      }
      if (e.key === 'Tab') {
        e.preventDefault()
        if (e.shiftKey) {
          ;(document.activeElement === ok ? cancel : ok).focus()
        } else {
          ;(document.activeElement === cancel ? ok : cancel).focus()
        }
      }
    }
    window.addEventListener('keydown', this.boundConfirmKey, true)
    cancel.focus()
  }

  /** Remove the confirm modal + detach its capture-phase key handler (#763). */
  private closeConfirm(): void {
    if (this.boundConfirmKey) {
      window.removeEventListener('keydown', this.boundConfirmKey, true)
      this.boundConfirmKey = null
    }
    this.dockRoot.querySelector(`#${CONFIRM_BACKDROP_ID}`)?.remove()
  }

  /** Lazily create the shared tooltip element in the dock root so it sits above
   * the dock (z-index 24 > dock 20, but below the danger dropdown 25 and the
   * confirm backdrop/modal 30/31, so it never covers an open menu or dialog). */
  private ensureTooltip(): HTMLElement {
    if (this.tooltipEl && this.tooltipEl.isConnected) return this.tooltipEl
    const el = document.createElement('div')
    el.id = TOOLTIP_ID
    el.className = 'pf-dock-tooltip'
    el.setAttribute('role', 'tooltip')
    this.dockRoot.appendChild(el)
    this.tooltipEl = el
    return el
  }

  /** Attach delegated pointer listeners to `#pf-dock` once. Delegation handles
   * dynamically rebuilt dock children (`render()` calls `replaceChildren`)
   * without re-wiring per element. Mouse-only — touch and keyboard users
   * already get the icon `aria-label`. */
  private attachTooltipDelegation(dock: HTMLElement): void {
    if (this.tooltipDelegated) return
    this.tooltipDelegated = true
    dock.addEventListener('pointerover', (e: PointerEvent) => {
      if (e.pointerType !== 'mouse') return
      const icon = (e.target as HTMLElement | null)?.closest<HTMLElement>(
        '.pf-dock-icon[data-tooltip]'
      )
      if (!icon || !dock.contains(icon)) return
      this.armTooltip(icon)
    })
    dock.addEventListener('pointerout', (e: PointerEvent) => {
      if (e.pointerType !== 'mouse') return
      const icon = (e.target as HTMLElement | null)?.closest<HTMLElement>(
        '.pf-dock-icon[data-tooltip]'
      )
      if (!icon || !dock.contains(icon)) return
      // Only dismiss when the pointer left the icon entirely (not just moved
      // between children of the same icon, e.g. an inline SVG).
      const related = e.relatedTarget as Node | null
      if (related && icon.contains(related)) return
      this.hideTooltip()
    })
  }

  /** Attach a delegated Tab-wrap focus trap to `#pf-dock` once (#777). The
   * dock element persists across re-renders, so a single listener handles
   * every rebuilt child set. Tab on the last `.pf-dock-icon` wraps to the
   * first; Shift+Tab on the first wraps to the last; middle buttons move
   * natively. This keeps focus inside the dock so Tab never escapes into a
   * plugin iframe or out of the overlay window (which would strand focus and
   * silence the window-level InputRouter shortcuts). The iframes already carry
   * `tabindex="-1"` (#780) as defense-in-depth; this trap is the actual wrap
   * mechanism since native Tab follows document order and never wraps.
   *
   * On WebKitGTK the backward Shift+Tab move is a native GTK focus traversal
   * that runs after DOM handlers and is not cancelable by `preventDefault()`
   * in any phase, so the keydown trap's backward branch alone cannot keep focus
   * in the webview. The leading dock sentinel (#781, {@link ensureDockSentinel})
   * catches that native move and redirects it; this keydown trap still owns the
   * forward wrap (last→first) and the jsdom-tested backward path. */
  private attachTabTrap(dock: HTMLElement): void {
    if (this.tabTrapDelegated) return
    this.tabTrapDelegated = true
    dock.addEventListener('keydown', (e: KeyboardEvent) => {
      if (e.key !== 'Tab') return
      // #777: When the danger dropdown is open, let Tab flow natively so it
      // can enter the menu from the trigger (the dropdown's own capture-phase
      // handler takes over once focus is inside). Without this guard the trap
      // would wrap the trigger's Tab back to the first dock button.
      if (this.menuOpen) return
      const buttons = Array.from(dock.querySelectorAll<HTMLButtonElement>('.pf-dock-icon'))
      if (buttons.length === 0) return
      const first = buttons[0]
      const last = buttons[buttons.length - 1]
      const active = document.activeElement
      if (e.shiftKey) {
        if (active === first) {
          e.preventDefault()
          last.focus()
        }
      } else if (active === last) {
        e.preventDefault()
        first.focus()
      }
    })
  }

  /** #781: Build (once) and return the leading dock sentinel — a
   * hidden-but-focusable element inserted as the first child of `#pf-dock` so
   * that backward Shift+Tab from the first dock icon lands on the sentinel
   * (still inside the webview) instead of escaping to a native GTK widget.
   *
   * Root cause: WebKitGTK's backward Shift+Tab is a native GTK focus traversal
   * that runs *after* the DOM `keydown` handlers and is *not* cancelable by
   * `preventDefault()` in any phase. When the first dock icon is the overlay's
   * first focusable, the native move has no previous DOM focusable and escapes
   * out of the webview to a GTK widget — and once focus leaves the webview, JS
   * `.focus()` cannot reclaim it (the keyboard then goes dead until a pointer
   * click re-focuses an icon). A reactive `focusout` "safety net" cannot fix
   * this: it fires after the escape, and `.focus()` can't cross back into the
   * webview. The sentinel instead *prevents* the escape by giving the native
   * move a safe in-webview previous focusable to land on; its `focusin` handler
   * then redirects to the last dock icon (backward wrap). Forward entry from
   * `<body>` also lands on the sentinel and is redirected to the first icon.
   *
   * Created once and reused across re-renders (`render()` re-inserts the same
   * node via `replaceChildren`), so the handler is attached a single time. */
  private ensureDockSentinel(): HTMLElement {
    if (this._dockSentinel) return this._dockSentinel
    const sentinel = document.createElement('div')
    sentinel.className = 'pf-dock-sentinel'
    sentinel.setAttribute('tabindex', '0')
    sentinel.setAttribute('aria-hidden', 'true')
    sentinel.addEventListener('focusin', (e: FocusEvent) => {
      const dock = document.getElementById(DOCK_ID)
      if (!dock) return
      const buttons = Array.from(dock.querySelectorAll<HTMLButtonElement>('.pf-dock-icon'))
      if (buttons.length === 0) return
      const first = buttons[0]
      const last = buttons[buttons.length - 1]
      // Backward Shift+Tab from the first icon lands here (the sentinel is the
      // previous DOM focusable) — wrap to the last. Any other entry (forward
      // from <body>, or a stray programmatic focus) goes to the first.
      if (e.relatedTarget === first) last.focus()
      else first.focus()
    })
    this._dockSentinel = sentinel
    return sentinel
  }

  /** Snapshot the currently-focused dock button's identity before a re-render
   * so focus can be restored to the rebuilt equivalent (#777). Returns `null`
   * when focus is not on a `.pf-dock-icon` within the dock. Identity is the
   * `data-plugin-id` (plugin icons) or `data-dock-role` (transport/danger). */
  private captureDockFocus(dock: HTMLElement): string | null {
    const active = document.activeElement
    if (!(active instanceof HTMLElement) || !dock.contains(active)) return null
    if (!active.classList.contains('pf-dock-icon')) return null
    return active.getAttribute('data-plugin-id') ?? active.getAttribute('data-dock-role') ?? null
  }

  /** Refocus the rebuilt dock button matching a pre-render identity (#777).
   * No-op when the identity is absent or the matching button no longer exists
   * (e.g. the plugin was disabled by the config push). */
  private restoreDockFocus(dock: HTMLElement, identity: string | null): void {
    if (!identity) return
    const sel =
      `.pf-dock-icon[data-plugin-id="${CSS.escape(identity)}"],` +
      `.pf-dock-icon[data-dock-role="${CSS.escape(identity)}"]`
    dock.querySelector<HTMLElement>(sel)?.focus()
  }

  /** Arm the show timer for an icon. Re-arming to a different icon cancels the
   * pending show first, so a quick sweep across the dock does not stack or
   * mis-target tooltips. */
  private armTooltip(icon: HTMLElement): void {
    if (this.tooltipTarget === icon) return
    this.hideTooltip()
    this.tooltipTarget = icon
    const label = icon.getAttribute('data-tooltip') ?? ''
    this.tooltipTimer = window.setTimeout(() => {
      this.tooltipTimer = null
      this.showTooltip(icon, label)
    }, TOOLTIP_DELAY_MS)
  }

  /** Position the shared label above the icon (flipping below when the dock is
   * at the top edge so the label stays on screen for any dock anchor). */
  private showTooltip(icon: HTMLElement, label: string): void {
    const el = this.ensureTooltip()
    el.textContent = label
    el.classList.add('pf-dock-tooltip--visible')
    // Measure after the visible class applies (the element is always laid
    // out, so offsetWidth/Height are real even while fading in).
    const tw = el.offsetWidth
    const th = el.offsetHeight
    const rect = icon.getBoundingClientRect()
    let left = rect.left + rect.width / 2 - tw / 2
    let top = rect.top - th - 8
    left = Math.max(8, Math.min(left, window.innerWidth - tw - 8))
    if (top < 8) top = rect.bottom + 8
    el.style.left = `${left}px`
    el.style.top = `${top}px`
  }

  /** Cancel the pending show timer, clear the armed target, and hide the
   * label. Called on pointer-leave, dock idle, destroy, and before re-render. */
  private hideTooltip(): void {
    if (this.tooltipTimer !== null) {
      window.clearTimeout(this.tooltipTimer)
      this.tooltipTimer = null
    }
    this.tooltipTarget = null
    this.tooltipEl?.classList.remove('pf-dock-tooltip--visible')
  }

  /** Close an open danger dropdown (#777). Returns `true` when a dropdown was
   * open and got closed, so the shell's Escape→hide handler can stop — the
   * first Escape closes the menu, a second one hides the dock. The confirm
   * modal has its own capture-phase Escape handler (with stopPropagation) so it
   * never reaches this path while open. */
  closeMenuIfOpen(): boolean {
    const wasOpen = this.menuOpen
    this.closeMenu()
    return wasOpen
  }

  /** Close any open dropdown / confirm modal (#763). Called by the shell when
   * the dock enters its idle state (so transient overlays don't outlive the
   * faded dock — the dropdown is a sibling of #pf-dock and the idle CSS only
   * hides #pf-dock) and by destroy() for teardown. */
  closeOverlays(): void {
    this.closeMenu()
    this.closeConfirm()
    this.hideTooltip()
  }

  /** Tear down transient overlays + detach window listeners (#763). Called by
   * the shell on destroy so a left-open modal never leaks its key handler. */
  destroy(): void {
    this.closeOverlays()
  }

  private buildFrame(plugin: PluginEntry, layout: PluginLayout): HTMLIFrameElement {
    const frame = document.createElement('iframe')
    frame.title = plugin.name || plugin.id
    frame.src = plugin.entry_uri
    frame.className = 'pf-plugin-frame'
    frame.setAttribute('sandbox', 'allow-scripts allow-same-origin')
    // #780: keep plugin iframes out of the tab sequence. The dock transport
    // <button>s are the only persistent Tab stops, so Tab cycles the dock and
    // wraps last<->first instead of escaping into a plugin iframe (where the
    // iframe's own document would own the keyboard and the parent `keydown`
    // listener — InputRouter — would stop firing, killing all overlay
    // shortcuts). A mouse click can still focus an iframe, but the keyboard
    // path no longer strands focus there. Plugins that want internal focus
    // manage it themselves within their sandbox.
    frame.setAttribute('tabindex', '-1')
    // Forward the effective per-plugin config into the iframe via postMessage
    // once it loads; plugins opt in by listening for { type: 'picframe:config' }.
    const cfg = { ...(this.pluginConfig[plugin.id] ?? {}) }
    frame.addEventListener('load', () => {
      try {
        frame.contentWindow?.postMessage(
          // #752: pass the panel anchor so the plugin can align its content to
          // the same corner (the iframe is a separate document; shell CSS can't
          // reach inside it). Plugins without a handler keep centering. The
          // per-edge content_offset lets the plugin pad its content from the
          // matching panel edge; defaults to 0 (flush) when absent.
          {
            type: 'picframe:config',
            pluginId: plugin.id,
            config: cfg,
            anchor: layout.position,
            content_offset: this.contentOffset
          },
          '*'
        )
        // #757: forward the latest media so a freshly auto-shown plugin (whose
        // iframe was not present when the live `picframe:media` message fired)
        // renders the current photo instead of its placeholder. Harmless for
        // plugins that ignore `picframe:media` (e.g. clock/weather).
        const media = this.mediaProvider?.()
        if (media) {
          frame.contentWindow?.postMessage({ type: 'picframe:media', media }, '*')
        }
        // #761: forward any cached per-plugin data (e.g. the clock extra-text
        // file contents the worker already pushed) so a freshly-opened panel
        // shows the latest value instead of waiting for the next poll.
        const pdata = this.pluginDataProvider?.()?.[plugin.id]
        if (pdata) {
          for (const [key, value] of Object.entries(pdata)) {
            frame.contentWindow?.postMessage({ type: 'picframe:data', key, value }, '*')
          }
        }
      } catch {
        /* cross-origin frames may reject postMessage; ignore */
      }
    })
    // Scale mode (#752): a plugin with a manifest `size` is laid out once at
    // that fixed design size (px), then the whole iframe is zoomed with
    // `transform: scale(layout.scale)` (a user-controlled factor). The panel is
    // sized to `design × scale` (see `applyPanelLayout`), so the iframe — at the
    // design size, scaled by `scale`, anchored top-left — fills the panel
    // exactly with no contain-fit aspect mismatch or background gaps. This
    // replaces container queries, which WebKitGTK does not resolve reliably
    // inside the overlay iframe (cqw → 0). A plugin without a manifest `size`
    // (fill mode) keeps the legacy fill (100% × 100%, no transform).
    const design = plugin.size
    if (design) {
      const scale = layout.scale ?? 1
      frame.style.position = 'absolute'
      frame.style.left = '0px'
      frame.style.top = '0px'
      frame.style.width = `${design.w}px`
      frame.style.height = `${design.h}px`
      frame.style.transform = `scale(${scale})`
      frame.style.transformOrigin = 'top left'
    }
    return frame
  }
}

/** A 0-1 brightness as the slider's whole percent, never below its minimum. */
export function brightnessPercent(value: number): number {
  return Math.max(MIN_BRIGHTNESS_PERCENT, Math.min(100, Math.round(value * 100)))
}
