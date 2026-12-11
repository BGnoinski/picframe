# Architecture: WebKitGTK Touch Overlay + Plugin System (#739)

Status: developer architecture document for the next-gen overlay. Keep aligned
with `src/picframe/core/{models,ports,renderers}`, `src/picframe/infrastructure/overlay/`,
`src/picframe/overlay_plugins/`, and `frontend/src/overlay/`. Issue #739 is the
authoritative task tracker; this document records the design decisions and the
data/control flow that survives a reset.

## 1. Goal & constraints

A transparent, pointer- and keyboard-enabled HTML overlay sits on top of the
pi3d photo (and above the GTK4 video surface) using **WebKitGTK embedded in a
GTK4 Wayland window**, with a **plugin architecture** so users can drop in their
own widgets (clock, weather, photo metadata + map, custom). It fills the gap
left by the removed pygame touch interface and supersedes the Electron-based
`picframe-overlay` with a lighter, **out-of-process**, event-bus-integrated
equivalent.

Non-negotiables (from the project rules):

- **Wayland only.** X11 is not a target.
- **The main process stays GTK/WebKit-free.** The browser engine runs in its
  own subprocess, mirroring the `gst_worker.py` GStreamer worker, because
  WebKitGTK is a heavy native stack that can crash or leak. A crash/leak is
  confined to the overlay surface and never takes down the frame.
- **The overlay is always present and always the input surface.** "Hide" means
  opacity 0 (transparent), not withdrawn — the Wayland surface stays on top and
  keeps capturing input so any touch/keyboard/mouse event wakes it back up.
  (This stacking requires a `wlr-layer-shell` compositor such as labwc; the
  fallback on non-layer-shell compositors does not stay on top — see §10.)
- **User config is persistent (`config.db3`); plugin code is stateless.**
  Per-plugin user values live under `overlay.plugin_config.<id>.*`, never inside
  the plugin directory, so a plugin dir is safe to update/replace without
  clobbering user values.

The feature is gated behind `overlay.enabled: false` by default and degrades
gracefully when WebKitGTK is absent, so incomplete phases never block the rest
of picframe.

## 2. Runtime component diagram

```
Main process (no GTK/WebKit)
  Event Bus ──OverlayConfigChangedEvent──▶ WebKitOverlayRenderer (IPC client)
  Event Bus ──RenderCommand (video reveal)─▶  (drives opacity 0/1)
  Event Bus ◀──InputEvent (republished)─────┐
                                            │
                              /tmp/picframe_overlay_<pid>.sock  (AF_UNIX, newline JSON)
                                            │
                                            ▼
Overlay subprocess (own process, GLib MainLoop + WebKitGTK)
  overlay_worker.py ──▶ WebView (transparent wlr-layer-shell Wayland surface)
                            │  JS bridge (window.picframe) — bidirectional
                            │  loads shell via file://  (plugins via file://)
                            └──▶ ws://localhost:<port>/ws/state  (live state, like the SPA)

Frontend SPA (separate Vite build → src/picframe/html/overlay/)
  shell.ts ─▶ InputRouter (pointer + keyboard) ─▶ bridge.sendAction(action)
          ─▶ Dock (plugin icons + active plugin iframe)
          ─▶ StateClient (/ws/state) ─▶ onMedia ─▶ dock.postToActivePlugin({picframe:media})
```

## 3. Process model (out-of-process, mirroring gst_worker.py)

The overlay runs in its **own process** (`overlay_worker.py`), spawned via
`subprocess.Popen` from the main process. The main process contains no
GTK/WebKit; the in-process `WebKitOverlayRenderer` is a thin IPC client (like
`GstVideoRenderer`) that talks to the worker over a Unix-domain socket.

- **`src/picframe/core/renderers/webkit_overlay_renderer.py`** —
  `WebKitOverlayRenderer(IOverlayController)`: spawns the worker with
  `GDK_BACKEND=wayland`, opens an `AF_UNIX` socket, runs a listener thread that
  republishes worker `InputEvent`s as `CommandEvent`s on the event bus,
  subscribes to `OverlayConfigChangedEvent` (forward `SetConfig`) and
  `RenderCommand` (video reveal → opacity). `_probe_webkit()` imports `gi` and
  tries `WebKit 6.0` (GTK4) then `WebKit2 4.1` (GTK3); if neither imports,
  `is_available()` returns `False` and `start()` publishes a
  `SystemErrorEvent(code="webkit_unavailable")` instead of spawning.
- **`src/picframe/infrastructure/overlay/overlay_worker.py`** — the worker:
  guarded `gi`/Gtk/WebKit import, GLib `MainLoop` + `WebKit.WebView`, transparent
  `wlr-layer-shell` surface (falls back to a plain borderless `Gtk.Window`,
  which is unsupported on non-layer-shell compositors — see §10),
  `window.picframe` JS bridge, GTK-free IPC plumbing (`handle_command`/`_serve`)
  that is unit-tested headless. `main()` is the subprocess entry point.

### Worker graphics stack (private Mesa workaround)

GTK 4.18's `gdk_display_create_egl_config` calls `eglChooseConfig` without
`EGL_RENDERABLE_TYPE`, so EGL applies the spec default `EGL_OPENGL_ES_BIT`
(OpenGL ES 1). Mesa built without OpenGL ES 1 (Raspberry Pi OS Trixie's Mesa
26.2; Mesa issue 16934) returns zero configs, GTK falls back to the Cairo
renderer, and WebKitGTK logs "Disabled hardware acceleration because GTK
failed to initialize GL". In that software path the overlay stops delivering
new frames after its first opacity fade, so the dock, closed panels and the
clock stay frozen on screen while the DOM is correct. GTK fixed the request
upstream (commit 49b300d8, November 2026), not yet in Trixie.

- The installer (`install_private_mesa` in `docs/user/install_picframe.sh`)
  downloads the newest `libegl-mesa0`, `mesa-libgallium` and `libgbm1` older
  than 26 from the apt sources (Debian's 25.0.x), unpacks them into
  `/usr/local/lib/picframe-mesa` (under `/usr` so WebKit's bubblewrap sandbox
  can read it), installs their non-Mesa dependencies, and removes the copy
  again if `ldd` reports a missing library. It does nothing when the system
  Mesa is older than 26.
- `WebKitOverlayRenderer._private_mesa_dir()` uses the copy only when it is
  present **and** `python -m picframe.infrastructure.os.egl_probe` (run in a
  child process, so libEGL never loads into the pi3d main process) reports
  that GTK's attribute list matches no config on the Wayland display. The
  decision is made once per renderer. A fixed system Mesa or GTK therefore
  switches the workaround off without a reinstall.
- The worker then gets `LD_LIBRARY_PATH=<dir>` and
  `GBM_BACKENDS_PATH=<dir>/gbm`; without the latter, the old `libgbm` loads
  the system's newer `dri_gbm.so` and WebKit crashes creating its view.
- If the worker does not come up with the copy, `_start_worker` retries once
  with the system Mesa, logs a warning, and does not use the copy again.
- Independently, the worker always gets `GDK_DISABLE=vulkan` (unless already
  set): GTK's Vulkan renderer flickers the transparent overlay on the Pi.

### Worker socket-connect timeout

After spawning the worker, the renderer waits for the subprocess to create its
`AF_UNIX` IPC socket file — the point at which `Gtk.init` + WebKitGTK have
finished booting in the worker. `_WORKER_SOCKET_TIMEOUT_SECONDS` bounds this
wait; the default is `20.0` seconds, which is ample on real Raspberry Pi
hardware (WebKitGTK boots in 1–3 s). If the socket does not appear in time
the renderer raises a `RuntimeError`, publishes a `webkit_unavailable`
`SystemErrorEvent`, and picframe continues without the overlay.

The deadline is overridable for slow environments via the
`PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT` environment variable (seconds, float):

```bash
PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT=180 picframe run
```

This is needed under **QEMU TCG software emulation** (no `/dev/kvm`), where
WebKitGTK boot takes ~2:20 instead of a few seconds and the 20 s default kills
the worker before it finishes initializing. On real hardware, or a VM with KVM
enabled, the override is unnecessary. See `docs/dev/testing-on-vm.md`.

## 4. IPC protocol

`src/picframe/core/renderers/overlay_ipc.py` mirrors
`picframe.core.renderers.ipc_protocol` (the GStreamer worker protocol). All
messages are **frozen dataclasses** with a `type` discriminator field so
`parse_overlay_ipc_message()` rebuilds the right subclass. Serialization is
newline-delimited JSON over the Unix-domain socket.

Commands (Main → Worker):

| Message | Fields | Purpose |
|---|---|---|
| `SetOpacityCommand` | `opacity: float` | 0.0 transparent / 1.0 opaque |
| `SetConfigCommand` | `config: dict` | Apply merged `overlay` config live (no restart) |
| `ReloadCommand` | — | Re-scan plugins / reload shell after a change |
| `NetworkResultCommand` | `request_id`, `request`, `ok`, `data`, `error` | Answer to a Wi-Fi plugin request; the worker pushes it to the `wifi` plugin as `picframe:data` with key `network` |
| `SettingsResultCommand` | `request_id`, `request`, `ok`, `data`, `error` | Answer to a Settings plugin request; the worker pushes it to the `settings` plugin as `picframe:data` with key `settings` |
| `ShutdownCommand` | — | Clean worker shutdown |

Events (Worker → Main):

| Message | Fields | Purpose |
|---|---|---|
| `ReadyEvent` | — | Worker finished initializing the surface |
| `InputEvent` | `action: str` | `prev`/`next`/`toggle` → translated to `Command` |
| `OverlayErrorEvent` | `details: str`, `code: str?` | e.g. WebKitGTK init failure |
| `VisiblePluginsChangedEvent` | `visible_plugins: tuple[str, ...]` | Dock toggle changed the expanded set → renderer republishes as `CommandEvent(SET_CONFIG, {overlay: {visible_plugins}})` (#765) |
| `NetworkRequestEvent` | `request_id`, `request`, `ssid`, `password` | `status`/`scan`/`connect` from the built-in Wi-Fi plugin; the renderer runs it against `INetworkManager` on a short-lived thread and answers with `NetworkResultCommand`. The password is excluded from `repr` |
| `SettingsRequestEvent` | `request_id`, `request`, `setting`, `value`, `password` | `status`/`set`/`set_password`/`clear_password` from the built-in Settings plugin; the renderer runs it against `FrameSettings` on a short-lived thread and answers with `SettingsResultCommand`. The password is excluded from `repr` |
| `OnScreenPluginsChangedEvent` | `on_screen_plugins: tuple[str, ...]` | On-screen (runtime) visibility changed (auto-hide fade/wake/`media_change` re-arm/toggle) → renderer republishes as `OverlayVisibilityChangedEvent` (runtime channel, **not** persisted) so the Remote tab tile highlights mirror the dock icon (#766) |

`parse_overlay_ipc_message()` returns `None` for malformed JSON or unknown
types so a bad line from the worker never crashes the listener. Input actions
map to playback `Command`s via `_command_for_input_action()`:
`prev`→`PREV`, `next`→`NEXT`, `toggle`→`PLAY`, `stop`→`STOP` (#740).
`rotate_display` maps to `Command.ROTATE_DISPLAY` (see "Display rotation"
below). `show_all`, `show_images` and `show_videos` are not playback commands:
the renderer stores them as `model.media_types` (see "Media type button"
below).

## 5. Config & plugin storage

The `overlay` section lives in `src/picframe/config/default_config.yaml` and
is modeled by the Pydantic `OverlayConfig` on `AppConfig`
(`src/picframe/api/models.py`). This model is the single blocking prerequisite
for the feature: Pydantic v2 `extra='ignore'` silently drops unknown YAML keys,
so an `overlay` section absent from the schema would be dropped entirely during
`picframe init` seeding.

```yaml
overlay:
  enabled: true
  backend: webkit
  plugin_dir: ~/.picframe/overlay-plugins
  enabled_plugins: [clock, meta, wifi, settings]
  visible_plugin: clock          # null = dock only
  display_mode: auto_hide        # persistent | auto_hide
  enabled_input_types: [touch, mouse, keyboard]
  key_bindings:                   # configurable shortcuts (#777); Esc is fixed
    prev: [ArrowLeft]
    next: [ArrowRight]
    toggle: [p]                    # moved off Enter/Space so native <button> activation wins
  idle_hide_seconds: 5.0
  transparent: true
  plugin_config: {}              # overlay.plugin_config.<id>.* per plugin
```

`ConfigService` reuses the `hardware_inputs` flatten/unflatten pattern
(`delete_app_config_prefix("overlay")` + re-write; `overlay` is on the
`get_nested_config` whitelist) and publishes an `OverlayConfigChangedEvent` on
every `overlay` write — distinct from the unrelated `RENDER_UPDATE_OVERLAY`
constant (the pi3d text/clock overlay). **Per-plugin user values persist in
`config.db3` under `overlay.plugin_config.<id>.*`** (flat dotted keys,
JSON-encoded), never inside the plugin directory. Effective config = manifest
defaults ← db overrides.

### Visible-plugins persistence (#765)

`overlay.visible_plugins` (a list of plugin ids expanded on screen; empty =
dock only) is the **single source of truth** for which panels are expanded,
shared by the touch overlay dock and the Remote/Appearance web tabs. Both UIs
write it through the **same** `CommandEvent(SET_CONFIG, {overlay:
{visible_plugins}})` path, so a toggle from either side persists to
`config.db3` and both refresh through the resulting `OverlayConfigChangedEvent`
round-trip — surviving `media_change` and restarts.

- **Web tabs** (`OverlayPanel.vue` / `OverlayAppearanceSection.vue`) call
  `configStore.saveWorkflowConfig({ overlay: { visible_plugins } })`, which
  hits `PUT /api/workflow-config` → `ConfigService` → `CommandEvent(SET_CONFIG)`.
- **Touch overlay dock** (`dock.ts`) toggles optimistically, then the shell's
  `onVisiblePluginsChange` callback calls the JS bridge `setVisiblePlugins(ids)`
  (`bridge.ts` → `{ action: "__set_visible_plugins", plugins: [...] }`). The
  worker sanitizes the payload (non-string entries dropped; missing/non-list
  `plugins` → empty tuple) and emits a `VisiblePluginsChangedEvent`. The
  renderer republishes it as the exact `CommandEvent(SET_CONFIG, {overlay:
  {visible_plugins}})` the REST endpoint publishes, so ConfigService persists
  it and the `OverlayConfigChangedEvent` reconciles the dock's optimistic update.
- **`media_change` auto-show** (`dock.ts` `showPluginIdle`) only expands a
  plugin while it remains in `visible_plugins`; collapsing a plugin (now
  persisted) keeps it collapsed across subsequent photo changes until the user
  expands it again — matching the remote-tab semantics.

### On-screen (runtime) visibility — `OverlayVisibilityChangedEvent` (#766)

`overlay.visible_plugins` is the **persisted** expanded set, but auto-hide is
a **transient** client-side CSS fade (`pf-plugin-panel--idle`) that never
writes `config.db3`. Without a runtime channel the Remote tab only sees the
persisted set, so its tile highlights stay lit during an auto-hide fade while
the dock icon correctly de-activates (#766). A separate runtime event keeps
them in sync:

- The dock's `emitOnScreen()` (hooked at the end of `setPluginIdle()` and
  `render()`) computes the on-screen set — expanded plugins whose panel exists
  and is **not** `--idle` — and diff-guards it (`sameIdSet`, order-independent)
  so only actual changes fire. The shell's `onOnScreenPluginsChange` callback
  calls the JS bridge `setOnScreenPlugins(ids)`
  (`bridge.ts` → `{ action: "__set_on_screen_plugins", plugins: [...] }`).
- The worker sanitizes the payload (non-string entries dropped; missing/
  non-list `plugins` → empty tuple) and emits an `OnScreenPluginsChangedEvent`.
  The renderer republishes it as an `OverlayVisibilityChangedEvent` (priority 3)
  — **not** a `CommandEvent(SET_CONFIG)`, since auto-hide must not persist.
- The `/ws/state` endpoint forwards it to browsers as
  `{ type: "OverlayVisibilityChangedEvent", on_screen_plugins: [...] }`; the
  player store calls `configStore.applyOverlayVisibility(ids)`, which replaces
  the transient `onScreenPlugins` ref. `OverlayPanel.vue`'s `isActive()` tile
  highlight is `visible_plugins.includes(id) && (onScreenPlugins === null ||
  onScreenPlugins.includes(id))` — so an auto-hidden tile de-highlights while
  staying in the persisted set, and tapping it still collapses (removes from
  config), matching the dock.

**Fresh-connect replay:** the `WebKitOverlayRenderer` caches the last
`OnScreenPluginsChangedEvent` on-screen set (lock-guarded). On
`CommandEvent(REQUEST_STATE)` — published by `/ws/state` on every fresh
browser connect — it replays the cached set as `OverlayVisibilityChangedEvent`
so the Remote tab's `onScreenPlugins` is seeded with the real (possibly
auto-hidden) state instead of falling back to `visible_plugins` (assume shown).
Before this a fresh connect while a panel was auto-hidden left its tile
highlighted until the next hide/wake event.

## 6. Plugin manifest & loader

A plugin is a directory under `overlay.plugin_dir` containing a `plugin.json`
manifest and an HTML entry (default `index.html`). The manifest loader
(`src/picframe/infrastructure/overlay/plugin_loader.py`) is **pure filesystem
IO** — it never imports WebKitGTK/GTK — and is the source of truth for
discovered plugins. A missing/empty `plugin_dir` yields `[]`; malformed
manifests are skipped with a warning so one bad plugin never breaks discovery.

`PluginDescriptor` (`src/picframe/core/models/overlay.py`) is an immutable
dataclass: `id` (defaults to the directory name), `name`, `description`, `icon`
(emoji fallback), `icon_svg` (inline SVG markup from an optional `icon.svg`
file — see *Dock icons* below), `trigger` (list of activation modes — see
*Activation modes* below), `position`, `size` (`{w,h}`), `requires`
(informational capability list), `default_display_mode`, `config_schema`,
`entry`, `directory`. `plugin_config_defaults()` and `validate_plugin_config()`
turn a `config_schema` into defaults and validate user payloads: unknown keys are
rejected, `required` fields must be present, declared `type`s
(`string`/`integer`/`number`/`boolean`) and `enum` constraints are enforced.

#### Activation modes (#757)

`trigger` is a **list of activation modes** (backward-compatible: a bare string
is normalized to a single-element list by `normalize_trigger()`). Every plugin
is **dock-activatable** — it appears in the dock and tapping its icon toggles
its panel, with duration governed by the existing #752 `display_mode`
(`persistent`/`auto_hide`) + per-plugin `idle_hide_seconds`.

`"media_change"` is a **composable additional activation mode**: a plugin
listing it (e.g. the built-in `text` plugin ships `["icon", "media_change"]`)
also **auto-shows on each media change**. On every `picframe:media` reaching
the shell, for each enabled plugin whose triggers include `"media_change"`,
the shell mounts the panel hidden, waits the image blend time (`time_fade`,
sourced from `model.fade_time` / `RendererConfig.time_fade` and injected into
the shell config by `WebKitOverlayRenderer`), then **wakes** it via the same
path as a dock tap — so the panel fades in and vanishes through the existing
#752 `auto_hide` + `idle_hide_seconds`, and any input wakes it early. This
replaces the legacy pi3d `show_text_tm` countdown; no fixed-countdown timing
path is reintroduced. Unknown trigger modes are rejected at load time.

Example `plugin.json`:

```json
{
  "id": "clock",
  "name": "Clock",
  "icon": "🕐",
  "trigger": "icon",
  "position": "top-right",
  "size": { "w": 320, "h": 240 },
  "config_schema": {
    "style": { "type": "string", "default": "digital", "enum": ["digital","analog"] },
    "show_seconds": { "type": "boolean", "default": false }
  }
}
```

### Dock icons (`icon.svg`)

The dock renders each plugin as an icon button. To stay **font-independent**
(no emoji font required) and **theme-aware** (inherits the dock text color), a
plugin may ship a single-color `icon.svg` alongside its `plugin.json`. The
loader reads that file into `PluginDescriptor.icon_svg`; the worker forwards it
to the shell as `PluginEntry.icon_svg`; `dock.ts` inlines the markup via
`innerHTML` (guarded by an `<svg`-root check) so the SVG inherits `currentColor`.
The SVG must use `stroke="currentColor"` (or `fill="currentColor"`) and a `24x24`
viewBox; the shell sizes it with `.pf-dock-icon svg { width: 1.5em; height: 1.5em }`.

The transport buttons (Previous / Play-Pause / Next) and the danger-menu trigger
+ items use the same inline-SVG approach via constants in `dock.ts` (e.g.
`SVG_PAUSE`, `SVG_PLAY`, `SVG_POWER`), so every dock icon is font-independent
and renders identically on the Pi and an Ubuntu VM. The danger-menu items are
sized with `.pf-danger-item svg { width: 20px; height: 20px }` (the menu row uses
a smaller font than the dock).

When a plugin ships no `icon.svg`, `icon_svg` is `""` and the dock falls back to
the manifest `icon` emoji. Emoji rendering (in the dock fallback *and inside
plugin content*, e.g. the weather plugin's condition glyphs) requires the system
color-emoji font `fonts-noto-color-emoji`, which the installer adds alongside
the WebKitGTK packages — see `docs/user/overlay.md` troubleshooting.

#### Hover tooltips

Each dock icon — transport buttons (Previous / Play-Pause / Next), plugin
icons, and the danger (power) trigger — carries a `data-tooltip` label. When a
**mouse** pointer rests on an icon for ~600 ms (`TOOLTIP_DELAY_MS`), the dock
shows a single shared `.pf-dock-tooltip` label centered above the icon (flipping
below it when the dock sits at the top edge so the text stays on screen for any
anchor). The controller uses **event delegation** on `#pf-dock`, so it survives
`render()`'s `replaceChildren` without re-wiring per element. It is mouse-only:
touch and keyboard users already get the icon `aria-label`, so the tooltip is a
mouse convenience, not an accessibility path. The label is hidden on
pointer-leave, dock idle, destroy, and before each re-render (`hideTooltip`,
called from `closeOverlays`).

## 7. API

`src/picframe/api/app.py` exposes three endpoints under `/api/overlay`, all
delegating to the injected `IOverlayController` (which uses the plugin loader):

- `GET /api/overlay/plugins` — descriptors with merged effective config
  (manifest defaults ← db overrides).
- `GET /api/overlay/plugins/{id}/config` — effective config for one plugin.
- `PUT /api/overlay/plugins/{id}/config` — validate against `config_schema`,
  persist under `overlay.plugin_config.<id>.*`, publish
  `OverlayConfigChangedEvent`. Returns 422 on invalid payload, 404 on unknown
  plugin.

When no controller is wired (overlay disabled), `GET /plugins` returns `[]`.

## 8. Composition root & graceful degradation

`src/picframe/main.py` constructs `WebKitOverlayRenderer` only when
`overlay.enabled` **and** `is_available()` are true, injecting it into
`create_app(overlay_controller=...)`. Start/stop happen in both shutdown paths
(signal handler + engine `finally` block). If WebKitGTK is absent the renderer
publishes `SystemErrorEvent(code="webkit_unavailable")` and picframe runs
unchanged. This is distinct from the compositor-absent case: a running
WebKitGTK on a non-`wlr-layer-shell` compositor silently degrades to the
plain-window fallback documented in §10 (no system error is published, but
the overlay renders behind video and loses input).

`src/picframe/core/services/bootstrapper.py` calls `_copy_overlay_plugins()`
during `picframe init`: built-in plugins ship as package data under
`picframe/overlay_plugins/` (declared via `picframe.overlay_plugins = ["**"]`
package-data in `pyproject.toml`) and are copied to
`~/.picframe/overlay-plugins/`. Built-in dirs are **force-overwritten** on every
init (code/manifest updates propagate) while **user-created** plugin dirs are
preserved. Per-plugin user config lives in `config.db3`, so overwriting built-in
code is safe.

Files used by more than one built-in plugin live in
`overlay_plugins/_shared/` and are copied the same way. The directory has no
`plugin.json`, so `PluginLoader` never lists it. Today it holds `keyboard.js`,
the on-screen keyboard of the Wi-Fi and Settings panels; a plugin loads it with
`<script src="../_shared/keyboard.js"></script>`. A classic script from a
sibling `file://` directory loads in the overlay (only `type="module"` scripts
are blocked under `file://`), and the worker already allows file access from
file URLs. The script defines `window.PicframeKeyboard.create(container,
{maxLength, onChange})`, which returns `value()`, `setValue()` and `clear()`;
`frontend/src/overlay/plugin-keyboard.test.ts` runs it in happy-dom.

`panel.js` holds what the Wi-Fi, Settings and address panels have in common,
as `window.PicframePanel`:

- `drawQr(canvas, rows, maxSize)` draws the QR rows the renderer sends, with
  the quiet zone. It returns false when there are no rows.
- `createRequester({type, dataKey, idPrefix, timeoutMs})` returns a
  `request(name, extra, callback)` that posts to the shell and matches each
  `picframe:data` answer to its callback by request id. A request with no
  answer in time gets an error result.
- `createIdleClose(closingEl, {isBusy})` closes the panel after 60 s without
  a touch or key press, with a countdown for the last 10 s, and never while
  `isBusy()` is true.
- `closePanel()` asks the shell to close the panel.
- `renderUploadAddresses(container, hosts, port, addressClass)` writes the
  "Upload photos at ..." lines.

`frontend/src/overlay/plugin-panel.test.ts` covers it. On the Python side, the
renderer builds every panel URL and QR code through `_frame_url` and
`_qr_rows`.

## 9. Frontend overlay shell

The overlay shell is a **second Vite multi-page build**
(`frontend/vite.overlay.config.ts`, `base: './'`, output
`src/picframe/html/overlay/`) so it is `file://`-loadable with relative assets.
`package.json build` runs both Vite builds. Files under
`frontend/src/overlay/`:

| File | Role |
|---|---|
| `overlay.html` | Vite entry for the shell page |
| `types.ts` | `OverlayShellConfig`, `PluginEntry`, `CurrentMedia`, `StateMessage` |
| `env.ts` | Parses `?ws=<port>&plugins=<uri>` from `location.search` |
| `bridge.ts` | `window.picframe.send`/`applyConfig` JS bridge to the worker |
| `state-client.ts` | Best-effort `/ws/state` WebSocket + auto-reconnect |
| `input.ts` | Keyboard routing from configurable `overlay.key_bindings` (prev/next/toggle); Tab/Enter/Space reserved for native focus/activation, Escape fixed to `onHide`; **any key wakes the dock** — bound keys follow a **two-step wake-then-navigate** model (first press on a hidden dock only wakes; the action fires on the next press once visible), reserved keys wake+passthrough, unbound keys wake only; device-class filtering via `enabled_input_types`; pointer wake; idle timer (#777, #780). **Mouse move/click, keyboard and Escape-wake wake the dock only; a touch tap also reveals the expanded panels** — auto-hide panels stay in their current state and appear solely via the dock-icon toggle or a `media_change` trigger (#766, #780) |
| `dock.ts` | Plugin icons + active plugin iframe; `postToActivePlugin()`; plugin iframes carry `tabindex="-1"` (defense-in-depth) **and** a delegated Tab-wrap focus trap on `#pf-dock` (Tab on the last `.pf-dock-icon` wraps to the first, Shift+Tab on the first wraps to the last; middle buttons move natively) keeps focus inside the dock so Tab can't escape into an iframe or out of the overlay window; the trap is guarded by `menuOpen` so Tab flows natively from a trigger into an open dropdown (the System menu or the media menu, which share one dropdown implementation); `render()` snapshots + restores the focused dock button across its `replaceChildren` rebuild; the danger dropdown is a self-contained focus scope (open focuses the first item, Tab/Arrows trapped within, Escape closes + refocuses the trigger), mirroring the confirm modal (#777, #780) |
| `shell.ts` | Orchestrator: DOM veil/content/dock, idle-hide fade, config apply, media forwarding; `onHide` toggles the dock via `pf-root--dock-idle` (Escape wake-when-hidden, dismiss-when-shown, dropdown-first) (#780) |
| `main.ts`, `style.css` | Bootstrap + transparent styling |

The worker loads the shell via `file://…?ws=<port>&plugins=<file uri>`
(`_shell_uri()`), because the shell cannot derive the WS port or plugin dir
from its `file://` origin. `_build_shell_config()` enriches the overlay config
with `_plugins`, `_ws_port`, and `_plugin_uri`, then `_push_config_to_shell()`
injects `window.picframe.applyConfig(payload)`. The shell boots by asking for
config via the `__request_config` action over the JS bridge.

### Input routing (parallel, always-on)

The shell binds to **Pointer Events** (`pointerdown`, unifying mouse/touch/pen)
**and** keyboard (`keydown`) **in parallel, always-on** — one handler code path
for all devices. `overlay.enabled_input_types` only lets users *disable* a
device class (e.g. touch on a kiosk); activity tracking counts any enabled
event. This lets the overlay be developed/tested with mouse + keyboard on
hardware with no touchscreen, then work identically once a touchscreen is
connected.

**Wake model (#766, #780):** a touch tap on the veil is a deliberate request
to see the overlay, so it calls `wake(true, true)`: the dock and every expanded
plugin panel (for example the clock) are revealed and their idle timers
re-armed, and everything fades again after the idle interval. Ambient input
(mouse move, mouse click, keyboard key, and Escape-wake) calls
`wake(true, false)`: it reveals and re-arms the **dock only** (navigation
chrome), leaving auto-hide plugin panels in their current state (faded stays
faded, a running countdown keeps counting down). Panels also appear via the
dock-icon toggle (`togglePlugin`) or a `media_change` trigger
(`scheduleMediaWake`, which calls `wake(false)` to reveal panels without the
dock). A full `wake()` (dock + panels) also runs on boot (`applyConfig`),
`media_change`, and dock-action wakes (transport buttons / danger-menu
confirm).

## 10. Video + overlay stacking (Z-order & opacity)

Z-order is pi3d (bottom) < GTK4 video host < WebKitGTK overlay (top). The
overlay is never withdrawn; opacity drives visibility:

- `RENDER_PROMOTE_VIDEO_REVEAL` → `SetOpacity(0.0)`: video shows through, but
  the surface stays on top and keeps capturing input.
- `RENDER_PARK_VIDEO_REVEAL` / `RENDER_WAKE_VIDEO_REVEAL` → `SetOpacity(1.0)`.
- Any wake event (`pointermove`/`pointerdown`/`keydown`/`touchstart`) raises
  opacity back to 1.0; after `overlay.idle_hide_seconds` idle it fades to 0
  again (same behavior for photos and videos).

`wlr-layer-shell` (via `gtk4-layer-shell`, `_setup_layer_shell()`) anchors the
surface to all four edges in the `OVERLAY` layer with exclusive zone `-1` and
on-demand keyboard, so it floats above pi3d/video while transparent and still
receiving input. It degrades to a plain borderless `Gtk.Window` when the
typelib is absent.

**Compositor requirement:** `wlr-layer-shell` is a hard requirement for the
documented stacking. `labwc` (the installer's default kiosk compositor), Sway,
and Hyprland implement the protocol; `cage`, Mutter, and Weston do not. On a
non-layer-shell compositor the plain-window fallback renders behind the GTK4
video host during playback (the overlay is hidden and loses input), so the
installer no longer ships `cage` and the `wayland-kiosk` display mode has been
removed. The fallback code path is retained only as a graceful degrade for a
half-installed `gtk4-layer-shell` on a `labwc` system, not as a supported
compositor path.

### Display rotation (dock orientation button)

`viewer.display_rotation` (0/90/180/270) is applied by
`DisplayRotationService` (`core/services/display_rotation.py`) through
`IDisplayOutput.set_rotation`, which runs `wlr-randr --output <name>
--transform <t>`. It is applied **only at startup**, in `main.py` before the
renderer, video worker and overlay are created:

- On a Pi 5 with the Touch Display 2 (DSI-2, native 1200x1920), a live
  `--transform 90` reflowed the layer-shell overlay to 1920x1200, but pi3d kept
  its 1200x1920 surface, and after rotating back it drew into a stale clipped
  viewport until Picframe was restarted. The video worker sizes its window at
  start the same way.
- labwc maps touch coordinates onto the rotated output without rotating them
  (a tap was scaled onto the landscape layout, not turned), so a rotated output
  needs a libinput calibration matrix. `Pi3dRenderer` writes it into the
  `<libinput><device category="touch">` block of the generated labwc `rc.xml`
  (`touch_calibration_matrix()` in `core/models/display.py`) before it
  reconfigures labwc at start; no block is written at 0 degrees.

So changing the rotation means restarting `picframe.service`. The service runs
`labwc --session "picframe run"`, so the restart also restarts labwc, which
resets the output transform to normal; startup then applies the saved rotation
again. The web Settings page lists `display_rotation` with the other
restart-required viewer keys (compared by value, not truthiness), and
`Pi3dRenderer._service_restart_signature()` includes it so the engine does not
try an in-process renderer restart for it.

The dock path:

1. `main.py` passes `display_rotation_service.dock_state` to
   `WebKitOverlayRenderer` as `display_rotation_state`; `_worker_config()` adds
   its result as `display_rotation: {available, rotation, portrait}` to every
   `SetConfigCommand`, and the worker passes it through to the shell.
2. `dock.ts` shows the orientation button only when `available` is true, with
   the icon and label of the orientation it switches to, and confirms first.
3. Confirm sends `rotate_display` through the bridge; the worker forwards it as
   an `InputEvent`, and the renderer publishes `CommandEvent(ROTATE_DISPLAY)`.
4. `DisplayRotationService` toggles from the rotation actually on screen
   (0<->90, 180<->270), saves it with `set_app_config` **before** publishing
   `CONFIG_CHANGED` and `CommandEvent(RESTART_SERVICE)`: `RESTART_SERVICE` is a
   high-priority command, so a queued `SET_CONFIG` could lose the race with the
   restart.

`available` is false (and `ROTATE_DISPLAY` is ignored) when the resolved output
is not in the `wlr-randr` listing, for example on the mock HAL.

### Media type button (photos / videos / both)

`model.media_types` (`all`, `images`, `videos`) filters the playlist in SQL
(`SqliteMediaRepository._build_media_where` adds `m.media_type = ?`; the
selection count's total leaves it out). The dock button follows the same
narrow path as the other dock actions; there is no generic config channel:

1. `WebKitOverlayRenderer._worker_config()` adds
   `media_types: FrameSettings.media_types()` to every `SetConfigCommand` when
   the renderer has a `FrameSettings`; without one the key is left out and the
   dock hides the button.
2. `dock.ts` shows the current choice as an icon right after Next. A tap opens
   a three-row `menuitemradio` menu (it reuses the System menu's dropdown,
   focus trap and Escape handling). Picking a different row updates the icon at
   once and sends `show_all` / `show_images` / `show_videos` through the
   bridge; there is no confirm, as the change is harmless.
3. The worker allowlists those three actions (`MEDIA_TYPE_ACTIONS` in
   `overlay_ipc.py`) and forwards them as `InputEvent`s. The renderer maps each
   to its fixed value and calls `FrameSettings.set_value("media_types", ...)`
   on a short-lived thread, the same validation and `SET_CONFIG` path as the
   Settings panel's **Show** choice.
4. `ConfigService` publishes `StateEvent(CONFIG_CHANGED, {updated_sections:
   [model]})`. `PlaybackEngine` rebuilds the playlist and, when the item on
   screen no longer matches the new choice, queues `CommandEvent(NEXT)` (so a
   playing video is stopped exactly as the Next button stops it; an empty
   playlist falls back to the no-files image). The renderer's
   `_on_state_event` handles the same `CONFIG_CHANGED` before its playback-state
   filter: if `media_types` differs from the value last sent, it re-sends
   `SetConfigCommand`, so the icon follows changes made on the web Settings
   page or in the Settings panel, and confirms the dock's own optimistic one.

### Display power-cycle (output destroy/recreate)

`WaylandDisplayPower.turn_off()` runs `wlr-randr --output <name> --off`, so the
compositor **destroys** that Wayland output. The layer-shell surface is bound
to that (now-destroyed) output, so labwc drops the view
(`view has no output, not updating geometry`). When the display is turned back
on (`wlr-randr ... --on`) the compositor creates a **new** output, but the
orphaned layer-shell surface never re-attaches to it, so the overlay stays
invisible until picframe is restarted. (pi3d's fullscreen surface survives the
cycle because it re-commits continuously on the main render loop; the one-shot
layer-shell surface in the separate worker process does not.)

The same orphaning happens for an **external** power-cycle — the monitor's
physical power button or a compositor-initiated DPMS sleep. Real-hardware
diagnostics (#755) showed labwc keeps `Enabled: yes` through a sustained off
(the connector is *not* removed while the monitor stays unplugged), but fires
a ~1 s HPD blip at the **on-transition**: the connector listing vanishes
momentarily then returns. That blip is only catchable by `wlr-randr` polling
at ≤ 0.5 s, and only then because the watcher parser matches the connector
name (first whitespace-delimited token, e.g. `HDMI-A-2`) rather than the
whole `wlr-randr` name line, which on real hardware carries a quoted human
description (`HDMI-A-2 "Samsung Electric Company SAMSUNG (HDMI-A-2)"`). The
in-process manager cannot see this either: `WaylandDisplayPower.is_on()` only
reflects picframe-initiated commands (it caches `self._is_on`), so no
`DisplayPowerEvent` is published for external cycles.

Fix (internal cycles): `DisplayPowerManager` publishes a
`DisplayPowerEvent(power_on=...)` on the event bus after a **real** display
state change (not on the idempotent "already in that state" skip branches).

Fix (external cycles, #755) is the **poll watcher** as the single proven
mechanism:

`DisplayOutputWatcher` (`infrastructure/os/display_output_watcher.py`) is
constructed in `main.py` only when the overlay is enabled and available. It
polls the configured output's presence/enabled state via `wlr-randr` (0.5 s
default, daemon thread) and publishes `DisplayPowerEvent` on observed
off->on / on->off transitions — edge-triggered, with no publish for the
startup baseline so it never emits a spurious power-on. It is a no-op when
`wlr-randr` is absent or the compositor lacks `wlr-output-management` (the
probe returns `None` and nothing is published), so headless/VM/dev
environments are unaffected. It deliberately polls rather than subscribing
to `Gdk.Display::monitor-added` / `monitor-removed`: that would drag a live
GLib/GTK main loop into the main process (violating the
keep-WebKit-out-of-process non-negotiable) and would miss DPMS-only blanks.

`WebKitOverlayRenderer` subscribes to `DisplayPowerEvent`; on power-on it
respawns the worker subprocess (`stop()` → `start()`) via a guarded
`_schedule_respawn()` helper run on a daemon thread, re-running the proven
`_build_surface()` / `_setup_layer_shell()` path against the now-live output.
`start()` re-pushes the cached overlay config so the shell boots with the
right plugins. The respawn is guarded so a burst of events cannot stack
restarts or race shutdown, and it is a no-op when the overlay is disabled
(display power-on never auto-enables the overlay). Because both the internal
command path and the external watcher poll publish the same
`DisplayPowerEvent` that collapses to a single respawn via the renderer's
restart guard, internal and external cycles heal identically. This mirrors
the worker-isolation non-negotiable: WebKitGTK can crash or leak, so respawn
rather than fix the live process.

### Wake-on-input while the output is off (#762)

While the Wayland output is destroyed by `wlr-randr --off` (or a compositor
DPMS blank), the overlay's JS listeners cannot fire — the layer-shell surface
is gone — so moving the mouse or pressing a key does nothing until picframe
re-creates the output itself. The **backend wake-on-input path** closes that
gap: a new `IWakeInputListener` port reads raw `/dev/input/event*` devices
*independent of any Wayland surface*, so it works in the off state.

`EvdevWakeAdapter` (`infrastructure/os/evdev_wake_adapter.py`) implements the
port using the `evdev` library (a Linux-only dependency, lazy-imported). It
listens **passively** (no `grab()`), so the compositor keeps receiving events
for normal UI while the display is on. It filters to pointer + keyboard
devices — touch devices are excluded by design (the surface is destroyed
while off, and touch-on-a-dark-screen is not a wake gesture) — and emits
`"mouse"` on relative pointer motion and `"keyboard"` on a key
press/repeat (releases are ignored).

`WakeOnInputService` (`core/services/wake_on_input.py`) turns those raw
events into `Command.DISPLAY_ON` on the event bus. It is gated by:

- **`overlay.enabled_input_types`** — only `mouse`/`keyboard` are
  wake-capable; `touch` never wakes (the service enforces this even if a
  future adapter emitted it). Disabling both classes from the web UI
  disables wake-on-input live (the service reloads on a `CONFIG_CHANGED`
  whose `updated_sections` contains `"overlay"`).
- **The current display state** — it is idempotent: `IDisplayPower.is_on()`
  is checked first, so an already-on display is never re-woken.
- **A 1 s cooldown debounce** — a burst of mouse moves while the display is
  still transitioning on publishes at most one `DISPLAY_ON`.

It deliberately publishes **only `DISPLAY_ON`**; the `PLAY` side-effect is
owned by `DisplayPowerManager`, keeping the single-owner responsibility
intact.

The HAL factory injects `EvdevWakeAdapter` on Linux when `evdev` is
importable and at least one `/dev/input/event*` device is readable;
otherwise it falls back to `MockWakeInputListener` (dev/CI/headless). The
picframe user must be in the **`input`** group for `/dev/input/event*`
access — the install script (`docs/user/install_picframe.sh`) already adds
this. The adapter degrades gracefully if a device is unreadable: it logs a
warning and skips that device rather than crashing.

### Why a worker self-report was attempted and reverted

An earlier Phase-2 design tried to make output loss event-driven: the worker
would connect `Gdk.Display::monitor-removed` on its window's `GdkDisplay` and
emit a `SurfaceOrphanedEvent` over the IPC channel, so the renderer could
respawn it without any polling. **This is architecturally impossible on the
target.** GTK4's `GdkWaylandDisplay` does not expose `monitor-removed` or
`monitor-added` — those are GTK3-era signals that were dropped in GTK4; a
`GdkWaylandDisplay` only offers `opened`, `closed`, `seat-added`, and
`seat-removed`. The `display.connect("monitor-removed", ...)` call failed on
every worker respawn, logging a misleading `connect failed` line while never
detecting a real orphan. Since the poll watcher (Phase 1) was already proven
on real hardware to self-heal on both physical monitor power-cycles and
UI-triggered `DISPLAY_OFF`/`DISPLAY_ON`, the dead self-report path was removed
to keep a single, proven mechanism.


## 11. Built-in plugins & postMessage protocol

Built-in plugins are self-contained static HTML (no build step) loaded via
`file://` in iframes:

- **clock** — analog (SVG hands) or digital styles, 12h/24h `clock_format`,
  `show_seconds`, `show_date`. Listens for `picframe:config`, and for
  `picframe:data` keys `extra_text` (the `/dev/shm/clock.txt` source) and
  `utc_offset_minutes` (see "Clock time zone" below).
- **weather** — OpenWeatherMap One Call 3.0 (`api_key`/`lat`/`lon`/`units`/
  `language`/`refresh_seconds`); graceful error handling.
- **meta** — current image EXIF + Leaflet map at GPS coords (CDN, offline
  text-coordinate fallback); tap-to-expand; updates on photo change.

The shell pushes data into the active plugin's iframe via `postMessage`
(`dock.ts`):

- `{ type: 'picframe:config', pluginId, config }` — effective per-plugin config,
  sent on iframe load and on config change. Plugins opt in by listening for it.
- `{ type: 'picframe:media', media }` — **new** (Phase 3): the shell's
  `StateClient.onMedia` callback forwards the current media to the active plugin
  via `dock.postToActivePlugin()`, so a plugin (e.g. `meta`) reacts to photo
  changes without its own WebSocket client. `CurrentMedia.location` carries the
  GPS `{lat, lon}` (or `null`).

### Clock time zone

The clock does not trust the browser's local time zone. WebKitGTK formats
local time through ICU, and ICU ships its own compiled copy of the tz rules,
separate from the system `tzdata` package and only updated with ICU. After a
rule change the two disagree: with tzdata 2026f and ICU 76.1 on Raspberry Pi
OS Trixie, America/Edmonton is permanent UTC-6 to the system but still MST
(UTC-7) to WebKit, so `new Date().getHours()` in the overlay was an hour
behind.

The overlay worker is a Python process, and Python's local time comes from the
system (`/etc/localtime` via libc). `overlay_worker.local_utc_offset_minutes()`
calls `time.tzset()` (so a zone changed with `timedatectl` is re-read) and
returns `datetime.now().astimezone().utcoffset()` in minutes. The worker pushes
it with the generic `applyPluginData` bridge as
`{ type: 'picframe:data', key: 'utc_offset_minutes', value }` to the `clock`
plugin: once when the shell finishes loading (`_on_load_changed` FINISHED), and
then every `CLOCK_UTC_OFFSET_REFRESH_MS` (30 s) from a GLib timeout armed in
`_build_surface` and cancelled in `_shutdown`. It is sent every time, not only
on change: a push made before the shell's bridge exists is dropped, and the
shell caches the last value per plugin and replays it into a clock panel that
mounts later. A DST transition or zone change therefore reaches the clock
within one interval. The worker logs the offset at INFO when it changes.

The clock renders from `new Date(Date.now() + offset)` read back with the
`getUTC*` accessors, and formats the date with `timeZone: 'UTC'`, so ICU's
zone rules never apply. Until the first push it falls back to browser local
time. Photo capture dates in the `text` and `meta` plugins still go through
browser local time: they would need the offset in force at the capture time,
not the current one, and only photos taken after a rule change differ.

### Wi-Fi plugin network channel

The **wifi** plugin sends network requests back to the frame (the **settings**
plugin has its own channel, below).
It posts `{ type: 'picframe:network', request_id, request, ssid?, password? }`
to the shell. The shell relays it over the bridge as `__network` only when the
message came from the `wifi` plugin's own iframe (`Dock.pluginIdForWindow`),
and the worker drops any `__network` message whose plugin is not `wifi` or
whose request is not `status`, `scan` or `connect`. The main process answers
through `NetworkResultCommand` and the shell's existing `applyPluginData`
push, so the result reaches the plugin as
`{ type: 'picframe:data', key: 'network', value }`. `status` and `connect`
answers are the `NetworkStatus` fields plus `web_port`, which the plugin uses
to show the upload page address, and `upload_qr`: the QR code for
`http://<ip>:<port>/upload` as rows of "1"/"0" module strings (built with
`segno` in `core/utils/qr_code.py`), or null when disconnected, without an IP
address, or if the code cannot be built. The plugin draws it on a canvas with
a quiet zone, so it needs no QR library itself. Request ids carry a per-load
prefix because the shell replays the last cached value into a freshly loaded
panel.

The channel needs no web UI password: it is only reachable from the frame's
own screen, like the danger-menu reboot and shutdown actions.

### Settings plugin channel

The **settings** plugin changes a fixed handful of settings and uses its own
channel, built the same way as the Wi-Fi one. It posts
`{ type: 'picframe:settings', request_id, request, setting?, value?, password? }`;
the shell relays it as `__settings` only from the `settings` plugin's iframe,
passing only those fields and only a boolean, finite number or string `value`
(anything else becomes `null`). The worker drops any `__settings` message whose
plugin is not `settings` or whose request is not `status`, `set`,
`set_password` or `clear_password`, and again replaces a non-scalar value with
`null`.

The renderer hands the request to `core/services/frame_settings.py`
(`FrameSettings`), which holds the allowlist. The plugin names a setting, never
a config key; the service maps it:

| Setting | Values | Writes |
|---|---|---|
| `slide_seconds` | 10, 30, 60, 120, 300, 600, 1800 | `model.time_delay` |
| `media_types` | `all`, `images`, `videos` | `model.media_types` |
| `picture_fit` | `blur`, `crop`, `mat` | `viewer.fit`, `viewer.blur_edges`, `viewer.mat_images` (`mat` restores `0.01`) |
| `clock_format` | `12h`, `24h` | `overlay.plugin_config.clock.clock_format` |
| `uploads` | boolean | `model.ingest_enabled` |
| `upload_auth` | boolean | `model.ingest_upload_auth` |

Config changes take the web API's path: the flat keys are stored in the config
repository first (the event bus is asynchronous, so the answer must not depend
on it), then a `CommandEvent(SET_CONFIG, nested)` lets `ConfigService` publish
`StateEvent(CONFIG_CHANGED)`, `RendererConfigUpdatedEvent` and
`OverlayConfigChangedEvent`. So `time_delay` is picked up by
`PlaybackEngine._refresh_model_timing`, `media_types` rebuilds the playlist
(see "Media type button"), the picture fit keys are in the
engine's live-refresh signature (the current picture is redrawn), the clock
widget gets its new config, and the ingest worker and upload routes read
`model.ingest_*` on every use.

`set_password` and `clear_password` go through `BasicAuthStore`, which
`main.py` now builds once and passes to both `create_app` and `FrameSettings`.
The store keeps the password as plaintext JSON in `basic_auth.json` (the same
as the web Settings page) and re-reads it on every web request, so a change
applies at once. `set_password` keeps an existing scope and username and turns
protection that was off on for `settings`; `clear_password`
(`BasicAuthStore.clear`) sets the scope to `none` and empties the password.
Every answer is the settings snapshot (whether a password is set and its scope,
never the password itself) plus `upload`: hostname, IP address, web port and
the upload QR rows, read from `INetworkManager` the same way as the Wi-Fi
plugin's. Like the Wi-Fi channel it needs no web password: whoever can touch the
frame can change these.

### Interactive panels

The Wi-Fi and Settings panels take touches, unlike display widgets. While
either is open the shell marks its panel `pf-plugin-panel--interactive` and
sets `pf-root--panel-open` on the root, which lifts the panel layer above the
veil (still below the dock). A tap on the veil closes the open interactive
panel, and so does a `picframe:close` message from that panel. Opening one from
the dock closes the other, through `Dock.hidePlugins`, so only one persist of
`visible_plugins` is sent.

### Content sizing & alignment convention

Plugins use one of two layout **modes**, driven entirely by whether the
manifest declares a `size`:

- **Scale mode** (manifest `size` present — clock, weather): the plugin lays
  out its content once at the fixed design size, and the **shell zooms the whole
  widget** with `transform: scale(layout.scale)`. The panel is sized to
  `design × scale`, so its aspect matches the widget **exactly** — no contain-fit
  background strips. The user controls one **Scale** slider; there is no
  width/height or content-alignment control.
- **Fill mode** (no manifest `size` — meta/Photo Info): the iframe fills the
  panel `100% × 100%`, and the user-controlled **Width**/**Height** enlarge the
  panel. The plugin's own content (e.g. the Leaflet map with `flex: 1`) absorbs
  the extra space, so a bigger panel shows a bigger map.

Both modes avoid container queries, which turned out to be unreliable in the
WebKitGTK overlay iframe (see *Why not container queries* below).

- **Design size** — declare `"size": { "w": 320, "h": 240 }` in `plugin.json`
  to opt into scale mode. The worker forwards it as `_plugins[i].size` in the
  shell config. Omitting `size` opts into fill mode.
- **Shell scaling** (`dock.ts`) — for a scale-mode panel the shell sizes the
  panel to `design × scale` (`applyPanelLayout`), lays the iframe out at the
  design size, and applies `transform: scale(layout.scale)` with
  `transform-origin: top left` anchored at `(0, 0)`. The whole widget — text,
  SVG, card — scales **uniformly**; because the panel aspect matches the
  widget, the scaled iframe fills the panel with no gaps. No `clientWidth`
  measurement or reflow is needed. For a fill-mode panel the iframe simply
  fills it (`100% × 100%`, no transform).
- **Plugin content units (scale mode)** — size content at the design size with
  `max(min_floor, calc(var(--w) * N/100))`, where `--w` is the design width
  declared once on `:root` (e.g. `:root { --w: 320px; }`). `N/100` is the old
  `Ncqw` value expressed as a fraction of the design width; `calc(var(--w) *
  N/100)` reproduces it exactly at the design size and the shell's `scale()`
  handles all resizing. The `max()` floors a shrunk widget at a legible size;
  there is **no upper cap** — the user decides how big is too big via the Scale
  slider.
- **Scale-mode panel is transparent; plugins paint their own background** —
  a scale-mode shell panel (`.pf-plugin-panel--scale`) has no background or
  shadow, so the photo shows through everywhere except behind the content.
  Each plugin paints its readability background on its *content container*
  (e.g. `.pf-digital` / `.pf-weather`) so the dark area hugs the content as
  tightly as possible; the analog clock uses a filled disc matching the face
  diameter instead of a square. Because the background is inside the iframe,
  `transform: scale()` scales it with the rest of the widget. Fill-mode
  panels (no manifest `size`) keep the shell `.pf-plugin-panel` background.
- **Plugin content units (fill mode)** — set `--w`/`--h` in px from
  `window.innerWidth/innerHeight` (and update them on `resize`) so
  `calc(var(--w) * N/100)` text sizing tracks the user-chosen panel dimensions.
  The meta plugin does this in `setVars()` and calls `map.invalidateSize()` on
  resize so the Leaflet map reflows.

**Why not container queries:** two on-device attempts failed against WebKitGTK
2.52 — `container-type` on `<html>` (`cqw` → 0 on the root element, whose
containing block is the iframe's Initial Containing Block) and on `<body>`
(content still did not scale, despite `cqw` resolving). Even if a future
WebKitGTK build fixed `<body>`, container queries only scale *content* and
leave the panel background fixed — the opposite of the desired widget-scaling
model. `transform: scale()` scales the entire iframe (content *and* its own
background) uniformly and works regardless of the WebKitGTK container-query
quirk, so it is the long-term approach.

A plugin that needs both-axis fit beyond uniform scale (e.g. a different
aspect crop) can still compute its own layout in JS, but the scale/fill modes
cover the common cases.

## 12. Web UI controls

There is **no separate overlay tab** — controls are split to match existing UX:

- **Remote view** (`components/remote/OverlayPanel.vue`) — discovered plugin
  list with enable/disable toggles (`overlay.enabled_plugins`) + visible-plugin
  selector (with "Dock only" = null); per-plugin config editor rendering
  `config_schema` fields by type (boolean→ToggleSwitch, integer/number→
  NumberField, enum→select, string→input). Live apply on save. No
  `configSchema.json` entries (data-driven SettingsView only). Pinia store
  `stores/overlay.ts` does `fetchPlugins()` and `updatePluginConfig()`;
  `overlay.*` settings persist via `configStore.savePartialConfig({ overlay })`.
- **Appearance view** (`components/OverlayAppearanceSection.vue`) — display-mode
  SegmentedControl (persistent vs auto_hide) + auto-hide seconds (shown only in
  auto_hide), idle-fade seconds, enabled-input-types checkboxes,
  transparent-surface toggle.

i18n keys live under `remote.touchOverlay.*` and `appearance.overlay.*` in
`en.json`/`de.json` (full key parity).

## 13. Tests

TDD throughout Phases 0–3; all gates green (pytest 891, mypy strict 88 files,
ruff clean, ruff format 163 files, frontend lint 0 errors, both Vite builds):

- `test/core/renderers/test_overlay_ipc.py` (9) — IPC message round-trips + parser.
- `test/core/renderers/test_webkit_overlay_renderer.py` (12) — mocked `gi`/WebKit: spawn, opacity from render actions, config forwarding, input republish, graceful degradation.
- `test/core/models/test_overlay.py` (11) — `PluginDescriptor`, `validate_plugin_config` defaults/required/type/enum/unknown.
- `test/infrastructure/overlay/test_plugin_loader.py` (10) — discovery, malformed manifest skip, `icon.svg` loading.
- `test/infrastructure/overlay/test_overlay_worker.py` (20) — headless GTK-free IPC plumbing, layer-shell wiring.
- `test/infrastructure/overlay/test_builtin_plugins.py` (7) — built-in manifests/config_schema validation + `icon.svg` presence.
- API endpoint tests in `test/api/test_app.py` (7); bootstrapper copy in
  `test/core/services/test_bootstrapper.py` (10).

The frontend gate is `yarn lint` + `vue-tsc` + both Vite builds (same as the
main SPA) plus the vitest suite (`yarn test`). `frontend/src/overlay/clockPlugin.test.ts`
loads the built-in clock plugin's inline script into happy-dom and drives it
with `picframe:config` / `picframe:data` messages. The **real-Wayland integration test**
(spawning a live worker on labwc) remains hardware-blocked — see issue #739
verification criteria.

## 14. Open / hardware-blocked

- End-to-end Phase-1 spike: `file://`→`ws://localhost` cross-origin WebSocket in
  WebKitGTK, and `wlr-layer-shell` availability on labwc, need a real Wayland
  display + WebKitGTK typelib to validate.
- A **controls plugin** (legacy menu replacement) is tracked separately and is
  out of scope for #739.
