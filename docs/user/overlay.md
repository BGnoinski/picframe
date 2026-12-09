# Touch Overlay & Plugins

Picframe can render a transparent HTML overlay on top of your photos and
videos, driven by **WebKitGTK** and a small **plugin system**. The overlay lets
you control playback with touch, mouse, or keyboard, and display widgets such
as a clock, weather, or the current photo's metadata and GPS map.

This is a frame-local feature (issue #739). The overlay is **on by default**,
with the Clock, Photo Info and Wi-Fi plugins active, so a frame that has no
network yet can join one from its touchscreen. It is only relevant on a
Raspberry Pi / Wayland display session. It degrades
gracefully: if WebKitGTK is not installed, picframe runs unchanged without the
overlay.

## Enabling or disabling the overlay

1. Open the web UI (the SPA served by picframe).
2. Go to **Settings → Touch Overlay → Enable touch overlay**, turn it on or off, and save.
   (Or set `overlay.enabled: true` and run `picframe init`, or write
   `overlay.enabled: 1` to the config database.)
3. Make sure the built-in plugins are present in `~/.picframe/overlay-plugins/`
   — `picframe init` copies them there (see *Plugin directory & updates*
   below).
4. Restart picframe (`picframe run`). Enabling the overlay is boot-gated, so a
   service restart is required for the change to take effect.

When WebKitGTK is available the overlay appears over the photo/video. When it
is not, picframe logs a `webkit_unavailable` system error and continues.

## Overlay settings

The overlay controls are spread across the three web UI views:

- **Settings → Touch Overlay** — the master on/off toggle, the active input
  device classes (`enabled_input_types`), the global idle fade
  (`idle_hide_seconds`), per-plugin configuration, and the per-plugin panel
  layout editor (position, size, content alignment, display mode, z-order, and
  a per-plugin idle fade).
- **Appearance → Touch Overlay** — the plugin catalog where you activate
  which plugins the frame offers (`enabled_plugins`).
- **Remote → Touch overlay** — the tile dock where you pick which activated
  plugin is expanded on the frame (`visible_plugin`), or collapse to dock only.

The full `overlay` config section (all keys below) is also writable directly:

| Setting | Values | Meaning |
|---|---|---|
| `overlay.enabled` | `true` / `false` | Master on/off. |
| `overlay.display_mode` | `auto_hide` / `persistent` | `auto_hide` fades the overlay to transparent after inactivity; `persistent` keeps it visible until you turn it off. |
| `overlay.idle_hide_seconds` | seconds | Seconds of inactivity before the overlay fades to transparent (auto_hide mode only; `0` keeps it always visible). Any input wakes it. |
| `overlay.enabled_input_types` | `touch`, `mouse`, `keyboard` | Which device classes are active. Uncheck one to disable it (e.g. touch on a kiosk). |
| `overlay.visible_plugin` | plugin id or `null` | Which plugin is currently expanded; `null` = dock only. |
| `overlay.enabled_plugins` | list of ids | Which plugins are loaded/active. |
| `overlay.plugin_dir` | path | Directory scanned for plugin sub-directories. |

Any wake event (pointer move, tap, key press, touch) brings the dock back; a
touch on the screen also brings back the expanded panels such as the clock.
After the idle interval (`overlay.idle_hide_seconds`, 15 seconds by default)
everything fades to transparent again. The
overlay is **always on top and always the input surface** — "transparent" does
not mean "off", so a tap always brings it back.

> **Waking a powered-off display:** while the screen itself is turned off
> (display power-off / monitor DPMS), the overlay surface is destroyed, so the
> in-page listeners above cannot fire. Picframe also runs a backend
> `evdev`-based input listener that reads `/dev/input/event*` directly and
> turns the display back on when you move the mouse or press a key — as long
> as `mouse` and/or `keyboard` are in `overlay.enabled_input_types` (`touch`
> never wakes the display). This needs the picframe user in the `input` group,
> which the install script adds automatically.

### Navigation

The whole overlay area captures input and routes it as playback commands:

- **Left third** → previous photo/video
- **Right third** → next photo/video
- **Center** → play/pause (toggle)

Mouse, touch, and pen all go through the same Pointer Events path, so the
overlay works identically once a touchscreen is connected.

### Photos / videos button

Right after the Next button, the dock shows what the slideshow is playing: a
photo icon for *Photos only*, a film camera for *Videos only*, or a stack with
a play mark for *Photos and videos*. Tap it to open a small menu with those
three choices; the current one is highlighted. Picking another applies straight
away, with no confirmation, because it is easy to undo: the playlist is rebuilt
and, if what is on screen no longer fits the choice (a video while you picked
*Photos only*, for example), the frame moves on to the next matching item.

The choice is saved as `model.media_types` (`all`, `images` or `videos`), the
same setting as **Show** in the Settings panel and on the web Settings page, so
it is kept across restarts, and the button follows a change made in either of
those places. If nothing in the library matches (no videos at all, say), the
frame shows its usual "no pictures" screen until you pick another choice.

The button is hidden when the frame was started without the settings service
the Settings panel uses.

### Remove button

Next to the photos / videos button, the bin icon ("Remove from frame") moves
whatever is on screen to the recycle bin, after a confirmation. A portrait pair
removes both photos. The frame then shows the next item. The files go to the
same recycle bin as the web Media page, where they can be restored for 30 days.

### Brightness button

The sun icon, in the system group before the orientation and System buttons,
opens a brightness slider under it. The slider starts at the screen's current
level (read with `brightnessctl`; an HDMI monitor starts at 100% because its
level is not read back) and changes the brightness as it moves, the same way
the Remote page's slider does. It stops at 5%, so it cannot turn the screen
fully dark; Display Off in the System menu does that. While the slider is open
the arrow keys move it instead of changing the photo. Tap the button again, tap
elsewhere or press Escape to close it.

### Portrait / landscape button

When Picframe finds the screen it drives (for example `DSI-2` on the Touch
Display 2), the dock shows an orientation button just before the System (power)
button. Its icon is the shape the screen will switch to: a wide rectangle
("Switch to landscape") while the picture is portrait, a tall one ("Switch to
portrait") while it is landscape. The button switches between the screen's
native orientation and a quarter turn (`viewer.display_rotation` 0 and 90).

Switching asks for confirmation first, because Picframe restarts to turn the
screen: the picture renderer and the video player size themselves once at
startup and cannot follow a live change of the screen size. The screen goes
blank for a few seconds, then comes back in the new orientation. The new
rotation is saved, so it is kept across restarts and reboots, and the
touchscreen is recalibrated to match. The restart uses the same sudoers rule as
the System menu's "Restart Picframe"; without it the rotation is saved but takes
effect only at the next manual restart.

The button is hidden when no rotatable screen is found (for example when
`wlr-randr` is missing or the compositor does not support output management).
For 180 or 270 degrees, use the Display Rotation setting in the web UI.

### Dock hover labels

When you use a **mouse**, resting the pointer on a dock icon for a moment shows
a small label above it — "Previous", "Play / Pause", "Next", the plugin's
display name (e.g. "Clock", "Weather"), "Showing: Photos only" (or the
current choice) for the photos / videos button, "Remove from frame" for the
bin button, "Brightness" for the sun button, "Switch to landscape" or
"Switch to portrait" for the orientation button, or "System" for the power
menu. This is a
mouse-only convenience; touch and keyboard users get the same text via the
icon's accessibility label.

## Built-in plugins

Seven plugins ship with picframe and are copied to
`~/.picframe/overlay-plugins/` by `picframe init`. Activate the ones you want from
the **Appearance** tab (Touch Overlay → Overlay plugins), configure their
options and panel layout under **Settings → Touch Overlay**, and pick the
ones to show on the frame from the **Remote** tab (Touch overlay tile dock).

### Clock

An analog or digital clock with optional date.

| Option | Type | Default | Notes |
|---|---|---|---|
| `style` | enum `digital`/`analog` | `digital` | Digital text clock or analog clock face. |
| `clock_format` | enum `12h`/`24h` | `24h` | 12-hour (AM/PM) or 24-hour. |
| `show_seconds` | boolean | `false` | Display a seconds indicator (updates every second). |
| `show_date` | boolean | `true` | Display the current date below the time. |

The clock follows the frame's system time zone (`timedatectl`). Picframe reads
the current UTC offset from the system every 30 seconds and passes it to the
clock, so a daylight saving change or a new time zone shows up within half a
minute without a restart. The browser engine that draws the overlay has its
own, older copy of the time zone rules, so the clock does not use them: when a
region changes its rules (for example Alberta's move to permanent UTC-6 in
November 2026), a current `tzdata` package is all the clock needs.

### Weather

Current weather from OpenWeatherMap One Call 3.0. **Requires a network
connection** and an API key.

| Option | Type | Default | Notes |
|---|---|---|---|
| `api_key` | string *(required)* | — | A One Call API 3.0 key from openweathermap.org. |
| `lat` | number *(required)* | — | Decimal degrees, e.g. `52.52`. |
| `lon` | number *(required)* | — | Decimal degrees, e.g. `13.405`. |
| `units` | enum `metric`/`imperial` | `metric` | metric = °C / m/s, imperial = °F / mph. |
| `language` | string | `en` | OpenWeatherMap language code, e.g. `en`, `de`. |
| `refresh_seconds` | integer | `600` | How often to re-fetch weather data. |

### Photo Info (meta)

Shows the current photo's EXIF metadata and a Leaflet map at the photo's GPS
coordinates. It updates automatically whenever the photo changes. The map uses
Leaflet from a CDN with an offline text-coordinate fallback; tap the map to
expand it fullscreen.

| Option | Type | Default | Notes |
|---|---|---|---|
| `show_map` | boolean | `true` | Render a Leaflet map when GPS coordinates are present. |
| `map_zoom` | integer | `13` | Leaflet zoom level (1–19). |
| `show_exif` | boolean | `true` | Display camera/lens/exposure metadata. |
| `date_format` | string | `YYYY-MM-DD HH:mm` | moment-style token format for the capture date. |

### Photo Caption (text)

The legacy pi3d text overlay, reimagined as an HTML widget. It shows the current
photo's title, caption, sender, file name, capture date, folder, and/or
location (whichever fields you enable), joined with a separator. By default it
shows who sent the picture and when it was taken, not the file name. Unlike the pi3d overlay,
the HTML version renders **above the video surface too**, so the same caption
shows during video playback.

It is **dock-activatable** like every plugin (tap its icon to show/hide it) and
additionally **auto-shows on each photo/video change**: after the image blend
finishes the caption fades in, then hides again after the auto-hide idle
interval (any input wakes it early). This replaces the legacy `show_text_tm`
countdown; configure the duration with the panel's `idle_hide_seconds`.

| Option | Type | Default | Notes |
|---|---|---|---|
| `format` | string | `title caption who date location` | Space-separated tokens to show: `title`, `caption`, `who`, `name`, `date`, `folder`, `location`. They always appear in that order. See the token list below. |
| `date_format` | string | `%b %d, %Y` | strftime-style format for the capture date. |
| `font_size` | integer | `40` | Base text size in design pixels (scaled with the panel). |
| `justify` | enum `L`/`C`/`R` | `L` | Text alignment: Left / Center / Right. |
| `opacity` | number | `1.0` | Text opacity (0–1). |
| `background_height` | number | `0.25` | Fraction of panel height (0–1) covered by the readability gradient at the bottom. |

Caption tokens:

| Token | Shows |
|---|---|
| `title` | The picture's embedded title (IPTC/XMP), if any. |
| `caption` | The picture's embedded caption, if any. |
| `who` | Who sent the picture: the part of the file name before the first ` - ` (space, hyphen, space). `Ben Gnoinski - IMG2096.jpeg` shows `Ben Gnoinski`. A file name without that separator shows nothing; hyphens without spaces around them, as in `2026-11-26.jpg`, do not count. |
| `name` | The whole file name. |
| `date` | The capture date, in `date_format`. |
| `folder` | The name of the folder holding the file. |
| `location` | The place name looked up from the picture's GPS position. |

The same tokens drive the legacy pi3d caption through `viewer.text_overlay_format`
(default `title caption who date location`), which is what shows under each
picture while this plugin is not enabled. An install that still had the old
default, `title caption name date folder location`, is moved to the new default
when picframe starts; any other value is left as you set it.

### Wi-Fi (wifi)

Joins a Wi-Fi network from the frame's own touchscreen, without another
device. The panel lists nearby networks with their signal strength and a lock
for secured ones, and shows the current connection. Tap a secured network to
type its password on the built-in on-screen keyboard (Shift for capitals,
`#+=` for symbols, Show to check what was typed), then tap Connect. Open
networks connect straight away. If connecting fails, the reason is shown and
the password stays so it can be corrected. While connected, the panel also
shows where to upload photos from a phone or computer on the same network:
`http://<hostname>.local:9000/upload` when `avahi-daemon` is running, and the
frame's IP address as a fallback for devices that cannot open `.local` names.
A QR code next to the addresses opens the upload page (by IP address) straight
from a phone's camera.

It uses the same NetworkManager (`nmcli`) support as Settings > Http > Wi-Fi,
so the same requirements apply (see the Wi-Fi section of the user manual). The
panel does not fade while typing. It closes when you tap Close, tap its dock
icon again, tap anywhere outside it, or leave it untouched for 60 seconds. For
the last 10 seconds it shows a countdown, and any tap on the panel keeps it
open; it also stays open while a scan or connection is still running. It has no options. Activate it from the **Appearance**
tab like any other plugin.

### Web Address (address)

Shows the frame's web address as a QR code, with the address written under it,
so a phone can scan it to open the Remote, Upload and Settings pages. It sits
in the top-left corner, opposite the clock, and is on by default. It has no
dock icon: it shows whenever the dock is up and fades with it (its manifest
uses the `with_dock` trigger). The address
uses the frame's IP address and web port (`http://<ip>:9000/` by default); the
frame checks the network when the overlay starts and then about once a minute
as photos change, so it follows a Wi-Fi change. While the frame has no network
the panel says to connect it to Wi-Fi instead. It has no options; move or
resize it under **Settings -> Touch Overlay** like any other panel.

### Settings (settings)

Changes a few everyday settings from the frame's own touchscreen, so the frame
can be looked after without a phone or computer. It is on by default (the gear
icon in the dock). Every change applies straight away, the same as saving it
on the web Settings page:

- **Change pictures every**: 10 s, 30 s, 1, 2, 5, 10 or 30 minutes
  (`model.time_delay`). A time set on the web page that is not one of these is
  shown below the choices and kept until you pick one.
- **Show**: *Photos and videos* (the default), *Photos only* or *Videos only*
  (`model.media_types` `all`, `images` or `videos`). The same choice as the
  dock's photos / videos button.
- **Picture fit**: *Whole picture, blurred edges* (the default:
  `viewer.fit` and `viewer.blur_edges` on, `viewer.mat_images` off), *Fill the
  screen and crop* (all three off) or *Mat frame* (`viewer.mat_images` 0.01,
  fit and blurred edges off). Any other mix set on the web page shows as
  Custom until you pick one. The picture on screen is redrawn with the new fit.
- **Clock**: 12-hour or 24-hour (the clock widget's Hour format).
- **Turn the screen off at night**: turns the display schedule
  (`viewer.display_schedule_enabled`) on or off. While it is on, the off and on
  times (`viewer.display_off_time`, `viewer.display_on_time`) can be moved in
  15-minute or 1-hour steps and are saved with Save times, and **When tapped at
  night, stay on for** sets `viewer.display_wake_timeout`: 5 min, 30 min,
  1 hour, or Until morning (0, the screen stays on until the next scheduled
  switch).
- **Photo uploads from phones**: turns `model.ingest_enabled` on or off. While
  on, the panel shows the upload page address and a QR code for it.
- **Web password**: shows whether the web pages ask for a password. Set
  password (or Change password) asks for the new password twice on the
  on-screen keyboard; protection that was off is turned on for the Settings
  page, protection that was on keeps its scope. Turn off asks again, then turns
  protection off and forgets the password. While the password protects the
  Settings page, **Ask for the password to upload** sets
  `model.ingest_upload_auth`.

Anyone who can touch the frame can change these, including the web password:
that is deliberate, the same as the Wi-Fi panel and the dock's reboot and
shutdown actions. The panel can change only the settings listed here. It
opens, closes and times out like the Wi-Fi panel (Close, its dock icon, a tap
outside it, or 60 seconds untouched with a 10 second countdown), and opening
one of the two closes the other.

## Managing plugins from the web UI

- **Remote → Touch overlay** lists discovered plugins with an enable/disable
  toggle and a "visible plugin" selector ("Dock only" means no plugin is
  expanded — only the icon dock shows). Each enabled plugin exposes its config
  form, rendered from the plugin's `config_schema` (toggles, number fields,
  selects, text inputs). Saving applies the change live (no restart needed).
- **Appearance → Overlay** is the plugin catalog: activate which overlay
  plugins the frame offers (`enabled_plugins`). Display behavior, idle/auto-hide
  timing, and per-plugin panel layout are configured under **Settings → Touch
  Overlay**.

Plugin settings persist in `config.db3`; plugin code is stateless, so you can
update a plugin's HTML without losing your config.

## Plugin directory & updates

- Plugins live as sub-directories of `overlay.plugin_dir`
  (`~/.picframe/overlay-plugins/` by default). Each sub-directory needs a
  `plugin.json` manifest and an HTML entry (default `index.html`).
- `picframe init` copies the **built-in** plugins there and **force-overwrites
  built-in dirs** on every init so manifest/code updates propagate. **Your
  own plugin directories are never touched.**
- Per-plugin user config is stored in `config.db3` under
  `overlay.plugin_config.<id>.*`, never inside the plugin directory — so
  replacing a plugin's files never loses your settings.

## Create your own plugin

A plugin is just a folder under `~/.picframe/overlay-plugins/` containing a
`plugin.json` manifest and an HTML file. It is loaded into an iframe and talks
to picframe through `postMessage`. No build step is required — plain HTML, CSS,
and JavaScript.

### 1. Create the plugin directory

```sh
mkdir -p ~/.picframe/overlay-plugins/hello
```

### 2. Write the manifest (`plugin.json`)

```json
{
  "id": "hello",
  "name": "Hello",
  "description": "A minimal example plugin.",
  "icon": "👋",
  "trigger": "icon",
  "position": "top-right",
  "size": { "w": 300, "h": 160 },
  "config_schema": {
    "greeting": {
      "type": "string",
      "default": "Hello, world!",
      "label": "Greeting",
      "help": "Text shown in the plugin."
    },
    "bold": {
      "type": "boolean",
      "default": true,
      "label": "Bold",
      "help": "Render the greeting in bold."
    }
  }
}
```

Manifest fields:

| Field | Required | Description |
|---|---|---|
| `id` | no (defaults to directory name) | Stable plugin identifier. |
| `name` | no | Human-readable display name shown in the web UI. |
| `description` | no | Short description shown in the web UI. |
| `icon` | no | Emoji or short label for the dock icon. |
| `trigger` | no | Activation modes. A string or list of strings from `"icon"` (dock icon tap — the default, every plugin) and `"media_change"` (auto-show on each photo/video change, composable with `"icon"`; the panel wakes after the image blend and hides via auto-hide) and `"with_dock"` (no dock icon; the panel is always mounted and shows and hides with the dock). A bare string is accepted for backward compatibility. |
| `position` | no | Default screen position, e.g. `"top-right"`. |
| `size` | no | `{"w": int, "h": int}` preferred size in pixels. |
| `requires` | no | Informational capability list, e.g. `["network"]`, `["map"]`. |
| `config_schema` | no | Per-plugin user configuration form (see below). |
| `entry` | no | HTML entry file relative to the plugin directory (default `index.html`). |

### 3. `config_schema` field definitions

Each key in `config_schema` is a field the web UI renders as an input and that
picframe validates before saving. A field definition is an object with:

| Property | Applies to | Description |
|---|---|---|
| `type` | all | One of `string`, `integer`, `number`, `boolean`. Defaults to `string`. |
| `default` | all | Default value (used when the user has not set one). |
| `required` | all | If `true`, the field must have a value (no default fallback). |
| `enum` | `string` | Restrict the value to one of the listed strings (rendered as a select). |
| `label` | all | Human-readable label shown in the web UI. |
| `help` | all | Helper text shown under the field. |

Validation rules: unknown keys are rejected, `required` fields must be present,
declared types are enforced (`integer`/`number` reject booleans), and `enum`
values are checked. Invalid saves return a 422 error.

### 4. Write the entry HTML (`index.html`)

The plugin receives its effective config (manifest defaults ← user overrides)
and, if it is the visible plugin, the current media, via `postMessage`:

```html
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Hello</title>
  <style>
    body { margin: 0; font-family: system-ui, sans-serif; color: #fff;
           background: rgba(15,23,42,0.78); padding: 1rem; }
    #greeting { font-size: 1.4rem; }
    #media { margin-top: .5rem; opacity: .8; font-size: .85rem; }
  </style>
</head>
<body>
  <div id="greeting">Hello, world!</div>
  <div id="media"></div>
  <script>
    var cfg = { greeting: "Hello, world!", bold: true };
    function render() {
      var el = document.getElementById("greeting");
      el.textContent = cfg.greeting;
      el.style.fontWeight = cfg.bold ? "700" : "400";
    }
    window.addEventListener("message", function (event) {
      var msg = event.data || {};
      if (msg.type === "picframe:config" && msg.config) {
        Object.keys(cfg).forEach(function (k) {
          if (msg.config[k] !== undefined) cfg[k] = msg.config[k];
        });
        render();
      } else if (msg.type === "picframe:media" && msg.media) {
        document.getElementById("media").textContent =
          msg.media.file_path || "";
      }
    });
    render();
  </script>
</body>
</html>
```

### 5. The `postMessage` protocol

Picframe sends messages to the active plugin's iframe via `window.postMessage`.
Listen for `message` events and check `event.data.type`:

| `type` | Payload | When sent |
|---|---|---|
| `picframe:config` | `{ pluginId, config }` | On iframe load and whenever the plugin's effective config changes. `config` is the merged (defaults ← user overrides) object. |
| `picframe:media` | `{ media }` | Whenever the current photo/video changes (only if the plugin is the visible plugin). `media` is a `CurrentMedia` object. |

`CurrentMedia` shape:

```ts
{
  file_path: string,        // path/URL of the current media
  media_type?: string,      // "image" | "video"
  location?: { lat: number, lon: number } | null,  // GPS coords, if present
  exif?: Record<string, any>                       // open-ended EXIF metadata
}
```

Plugins are sandboxed in iframes loaded over `file://`. They do **not** need
their own WebSocket client — the shell forwards media for them. If your plugin
needs network access (like `weather`), it can `fetch()` directly from its own
origin; note `requires: ["network"]` is informational only.

### 6. Reload and use

After adding the plugin, trigger a reload so picframe re-scans the plugin
directory (the web UI does this automatically when you change overlay settings;
or run `picframe init` / restart). Activate it under **Appearance → Touch
Overlay → Overlay plugins**, configure it and tune its panel layout under
**Settings → Touch Overlay**, and expand it on the frame from the **Remote →
Touch overlay** tile dock.

## Troubleshooting

- **The clock is an hour (or more) off.** The clock shows the frame's system
  time zone. Check it with `timedatectl`, set it with
  `sudo timedatectl set-timezone <Area/City>`, and keep the `tzdata` package
  current (`sudo apt install --only-upgrade tzdata`) so recent rule changes are
  known. If `timedatectl` shows the right local time but the overlay clock does
  not, look for "Clock UTC offset is now" in `journalctl -u picframe -b`
  (logged at INFO when the offset changes): until the first offset arrives
  after startup the clock uses the browser engine's own zone rules, which can
  be out of date.
- **The overlay stops updating: the dock will not hide, a closed panel leaves
  a dark box, or the clock stops.** The overlay is drawing without the GPU and
  has stopped repainting. On Raspberry Pi OS Trixie with Mesa 26.x, GTK 4.18
  cannot get a graphics config from Mesa (that Mesa build has no OpenGL ES 1,
  and GTK's request falls back to it; Mesa issue 16934), so GTK and WebKitGTK
  draw in software, and that path stops repainting after a fade. The installer
  works around it by putting a copy of Debian's older Mesa in
  `/usr/local/lib/picframe-mesa`; Picframe loads it for the overlay only, and
  only when a startup check shows the system Mesa is affected, so it stops
  using it by itself once a fixed Mesa or GTK is installed. Check the log:

  ```bash
  journalctl -u picframe -b | grep -i -E "private Mesa|hardware acceleration"
  ```

  "uses the private Mesa" means the workaround is active. "Disabled hardware
  acceleration because GTK failed to initialize GL" means the overlay is in
  software mode: re-run the installer to add the Mesa copy. If the overlay
  fails to start with the copy, Picframe retries once with the system Mesa and
  logs a warning. To remove the workaround, delete the directory and restart:

  ```bash
  sudo rm -rf /usr/local/lib/picframe-mesa
  sudo systemctl restart picframe.service
  ```

  Picframe also turns off GTK's Vulkan renderer for the overlay
  (`GDK_DISABLE=vulkan`), because it makes the transparent overlay flicker on
  the Raspberry Pi; set `GDK_DISABLE` in the service environment to override.
- **Overlay does not appear.** Ensure `overlay.enabled` is on and WebKitGTK is
  installed. The installer installs the WebKitGTK packages by default
  (`gir1.2-webkit-6.0`, `gir1.2-gtk4layershell-1.0`, and
  `libgtk4-layer-shell0`); if you used `--disable-overlay` or are on an older
  OS release that lacks them, add them manually:

  ```bash
  sudo apt install gir1.2-webkit-6.0 gir1.2-gtk4layershell-1.0 libgtk4-layer-shell0 fonts-noto-color-emoji
  ```

  The renderer probes the GTK4 typelib (`WebKit 6.0`) first, then the GTK3
  fallback (`WebKit2 4.1`). If WebKitGTK is absent, picframe logs a
  `webkit_unavailable` system error and continues without the overlay.
- **Dock icons render as "tofu" boxes.** All dock icons — the transport
  buttons (prev/play/pause/next), the danger menu (power), and the per-plugin
  icons — are crisp inline SVG colored with `currentColor`, so they do not need
  an emoji or symbol font and render identically on the Pi and an Ubuntu VM.
  The only font-dependent fallback is a plugin that ships no `icon.svg`: the
  dock then uses the manifest `icon` emoji, which needs `fonts-noto-color-emoji`
  (pulled in by the installer) to render in color:

  ```bash
  sudo apt install fonts-noto-color-emoji
  ```

- **Emoji inside plugin content (weather conditions, the 📍 pin) show as
  "tofu".** Plugin HTML runs inside a sandboxed WebKitGTK iframe and relies on
  the system color-emoji font for any emoji it renders (the weather plugin
  maps conditions to ☀️/⛅/🌧️/❄️, the meta plugin shows a 📍 pin). Install
  `fonts-noto-color-emoji` (the installer adds it automatically) so emoji
  render in color instead of empty boxes:

  ```bash
  sudo apt install fonts-noto-color-emoji
  ```
- **Clock overlay invisible, but photos/video play fine.** The `wlr-layer-shell`
  surface is created via `gtk4-layer-shell`. That project ships two packages:
  `gir1.2-gtk4layershell-1.0` (the *typelib*, which imports without the runtime
  library) and `libgtk4-layer-shell0` (the *runtime* `.so`, which the typelib
  `dlopen`s lazily on first call). If only the typelib is installed,
  `Gtk4LayerShell.init_for_window()` silently fails, the surface never becomes
  a layer surface, and it renders behind pi3d — so the clock (white text on a
  transparent surface) is invisible while photos keep playing. The fix is to
  install the runtime package and restart the service:

  ```bash
  sudo apt install libgtk4-layer-shell0
  sudo systemctl restart picframe.service
  ```

  Picframe detects this mismatch at startup and logs a WARNING naming the
  missing package; the installer's verification step also probes the runtime
  `.so` directly (via `ctypes`) so it catches "typelib present, `.so` absent".
- **Compositor does not support `wlr-layer-shell`.** The touch overlay keeps
  its transparent surface above the GTK4 video host using the Wayland
  `wlr-layer-shell` protocol. `labwc` (the installer's default kiosk
  compositor), Sway, and Hyprland implement it; `cage`, Mutter, and Weston do
  not. On a compositor without `wlr-layer-shell` the overlay degrades to a
  plain `Gtk.Window` that renders behind the GTK4 video host during playback,
  so the clock disappears and touch input over video is lost. Use
  `--display-mode labwc-kiosk` (or an `existing-wayland` session running a
  layer-shell compositor). The installer no longer ships `cage`.
- **Built-in plugins missing.** Run `picframe init` to copy them to
  `~/.picframe/overlay-plugins/`.
- **Plugin not listed.** Check that the directory contains a valid
  `plugin.json`. Malformed manifests are skipped with a warning in the picframe
  log; one bad plugin never breaks discovery of the others.
- **Config save rejected (422).** A field value failed validation against the
  plugin's `config_schema` (wrong type, unknown key, missing required field, or
  value outside `enum`). The web UI shows the validation error inline.
- **Video shows through a fully opaque overlay.** That is expected: during
  video playback the overlay fades to opacity 0 so the video is visible, but it
  stays on top and keeps capturing input — tap anywhere to bring it back.
- **Overlay starts then immediately disables (`webkit_unavailable`) on a slow
  machine / VM.** The main process gives the WebKitGTK worker a fixed window
  (20 s) to finish booting and create its IPC socket. On real Raspberry Pi
  hardware this takes 1–3 s, but under QEMU software emulation (TCG, no
  `/dev/kvm`) WebKitGTK can take ~2:20 to boot and the 20 s deadline kills the
  worker before it is ready, so the overlay is reported unavailable. Raise the
  deadline with the `PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT` environment
  variable (seconds):

  ```bash
  PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT=180 picframe run
  ```

  On real hardware, or a VM with KVM enabled, you do not need this. Enabling
  KVM in the VM is the better long-term fix. See
  [Testing picframe on a QEMU VM](../dev/testing-on-vm.md) for the full VM
  setup (labwc session, `xdg-desktop-portal-wlr`, KVM).
