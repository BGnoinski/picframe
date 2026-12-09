# Picframe Configuration & Setup Manual

This document provides comprehensive instructions for configuring and setting up Picframe. It is divided into standard user instructions and extended developer guidelines.

---

## Part 1: Standard User Instructions

Picframe uses a centralized configuration management system backed by SQLite and validated by Pydantic.
The installed `picframe` command uses the next-generation CLI. The public
commands are `picframe init` and `picframe run`; legacy direct
`picframe configuration.yaml` startup is not part of the next-generation public
entry point.

### Quick Install From GitHub

On Raspberry Pi OS / Debian-style systems, download the installer script from
GitHub, make it executable, and run it with `sudo`:

```bash
curl -fsSL \
  https://raw.githubusercontent.com/helgeerbe/picframe/main/docs/user/install_picframe.sh \
  -o install_picframe.sh
chmod +x install_picframe.sh
sudo ./install_picframe.sh
```

For testing from the development branch, use `dev` instead of `main`:

```bash
curl -fsSL \
  https://raw.githubusercontent.com/helgeerbe/picframe/dev/docs/user/install_picframe.sh \
  -o install_picframe.sh
chmod +x install_picframe.sh
sudo ./install_picframe.sh --branch dev
```

The current helper script installs the required APT packages, configures basic
hardware access groups and power-management sudoers rules, creates a virtual
environment at `~/picframe_env`, installs Picframe from GitHub `main` by
default, provisions the selected locale, and runs:

```bash
~/picframe_env/bin/picframe init --force
```

After installation, start Picframe manually with:

```bash
~/picframe_env/bin/picframe run
```

On Raspberry Pi OS Lite, create the default media and deleted-media folders
before the first service start:

```bash
mkdir -p ~/Pictures ~/DeletedPictures
```

If Picframe already started before `~/Pictures` existed, create the directory
and restart the service once so the media watcher can attach to it:

```bash
sudo systemctl restart picframe.service
```

Installer options:

```bash
# Use defaults without prompts
sudo ./install_picframe.sh --yes

# Install Picframe from GitHub dev
sudo ./install_picframe.sh --branch dev

# Install Picframe from GitHub dev and enable boot startup
sudo ./install_picframe.sh --branch dev --enable-service

# Select a locale and generate it if it is missing
sudo ./install_picframe.sh --locale de_DE.UTF-8

# Install from a local checkout
sudo ./install_picframe.sh --source local --local-path /home/pi/Development/picframe

# Install from PyPI
sudo ./install_picframe.sh --source pypi

# Skip the WebKitGTK touch overlay packages (low-perf platforms)
sudo ./install_picframe.sh --disable-overlay
```

#### Optional Systemd Boot Service

Pass `--enable-service` to create `/etc/systemd/system/picframe.service` and
enable Picframe on boot:

```bash
sudo ./install_picframe.sh --enable-service
```

#### Finding the Frame on the Network

Raspberry Pi OS runs `avahi-daemon`, which publishes the frame as
`<hostname>.local` on every network it joins, so the web interface is at
`http://<hostname>.local:9000/`. Set the hostname in Raspberry Pi Imager (for
example `picframe`) when writing the SD card; the default `raspberrypi` clashes
when two Pis share a network. The installer also writes
`/etc/avahi/services/picframe.service`, which announces the web interface as an
`_http._tcp` service so network browsers list it with the right port. It is
skipped when `avahi-daemon` is not installed. Older Android phones may not
resolve `.local` names; use the frame's IP address instead, shown in Settings >
Http > Wi-Fi.

On Raspberry Pi OS Lite the default service display mode is `labwc-kiosk`,
which starts Picframe inside the `labwc` Wayland compositor instead of
requiring a full desktop environment. The installer enables `seatd` for the
kiosk compositor mode. In `labwc-kiosk` mode Picframe writes its own labwc
rules so the pi3d window and the GTK video window use the same configured
`viewer.display_x`, `viewer.display_y`, `viewer.display_w`, and
`viewer.display_h` display rectangle.

> **Compositor requirement:** `labwc-kiosk` (the default) is the supported
> kiosk compositor. The touch overlay uses the Wayland `wlr-layer-shell`
> protocol to keep its transparent surface above the GTK4 video host and stay
> input-capturing while invisible; `labwc` implements this protocol. `cage`
> does **not** implement `wlr-layer-shell`, so the overlay would fall back to
> a plain window that renders behind the video host during playback (the clock
> becomes invisible and touch input is lost). For this reason the installer no
> longer ships or supports `cage`, and the `wayland-kiosk` display mode has
> been removed. If you already run a `wayland-kiosk` service unit written by
> an older installer, re-run the installer (or switch to `--display-mode
> labwc-kiosk`) to regenerate the service file.

`existing-wayland` runs Picframe directly under an already-started Wayland
session compositor. It is only supported when that compositor implements
`wlr-layer-shell` (e.g. `labwc`, Sway, or Hyprland); compositors that lack it
(cage, Mutter, Weston) leave the touch overlay unable to stack above video.

```bash
sudo ./install_picframe.sh --enable-service --display-mode labwc-kiosk
```

Service commands:

```bash
sudo systemctl status picframe.service
sudo systemctl start picframe.service
sudo systemctl stop picframe.service
sudo systemctl disable picframe.service
```

#### Touch Overlay Packages (WebKitGTK)

The installer **installs the WebKitGTK touch overlay packages by default**
(`gir1.2-webkit-6.0`, `gir1.2-gtk4layershell-1.0`, and `libgtk4-layer-shell0`).
These are needed for the
touch overlay and plugin system described in
[Overlay & Plugins](overlay.md). The overlay is on by default, with the
Clock, Photo Info, Wi-Fi, Settings and Web Address plugins active, so a frame
without a network can join Wi-Fi from its own touchscreen on first boot. Turn it off from the web
UI's **Settings > Touch Overlay > Enable touch overlay** toggle (or by
setting `overlay.enabled` to `false`; see the overlay docs). The toggle is
boot-gated, so restart the picframe service after changing it.

The overlay's built-in **Photo Caption** (`text`) plugin replaces the legacy
pi3d text overlay as an HTML widget that auto-shows the current photo's
title/date/location on each change (and works over video too); see
[Overlay & Plugins → Photo Caption](overlay.md#photo-caption-text). The legacy
`viewer.show_text*` keys still drive the pi3d renderer until that renderer is
removed; the migration to `overlay.plugin_config.text.*` is tracked separately.

Both captions show who sent the picture and when it was taken by default
(`viewer.text_overlay_format: title caption who date location`). `who` is the
part of the file name before the first ` - `, so `Ben Gnoinski - IMG2096.jpeg`
is captioned `Ben Gnoinski`. Add `name` or `folder` to show the file name or its
folder again; the web UI's **Appearance** page has a toggle for each field. See
the Photo Caption section of the [overlay docs](overlay.md#photo-caption-text)
for the full token list.

The packages require Raspberry Pi OS **Trixie** or Ubuntu **24.04+**. On older
releases (e.g. Bookworm) the typelib is absent, so the installer **soft-fails**:
it prints a warning, skips the overlay packages, and Picframe runs unchanged
without the overlay.

On a low-performance platform where you want to skip the overlay packages
entirely, pass `--disable-overlay`:

```bash
sudo ./install_picframe.sh --disable-overlay
```

A typical full install with boot service and the overlay ready is simply:

```bash
sudo ./install_picframe.sh --enable-service --display-mode labwc-kiosk
```

To add the overlay packages later on a box that was installed with
`--disable-overlay`:

```bash
sudo apt install gir1.2-webkit-6.0 gir1.2-gtk4layershell-1.0 libgtk4-layer-shell0
```

#### Updating an Existing Service Install

For a service-based install that uses the installer-created virtual
environment at `~/picframe_env`, stop the service, activate the environment,
upgrade the package, then start the service again:

```bash
sudo systemctl stop picframe.service
source ~/picframe_env/bin/activate
python -m pip install --upgrade "git+https://github.com/helgeerbe/picframe.git@dev"
deactivate
sudo systemctl start picframe.service
sudo systemctl status picframe.service
```

Use `@main` instead of `@dev` for the stable branch, or use
`python -m pip install --upgrade picframe` for a PyPI install. Do not use
`picframe init --force` for a routine update because it recreates runtime
databases.

### Initialization (`picframe init`)

When you run `picframe init`, the application bootstraps your environment (defaulting to `~/.picframe`).

The default runtime directory layout is:

```text
~/.picframe/
  data/
    config.db3          # Persistent runtime configuration
    media_cache.db3     # Rebuildable media metadata and playback statistics
    cache/              # Generated image/video transition artifacts
    fonts/              # Packaged renderer fonts
    mat/                # Packaged matting textures and patches
    shaders/            # Packaged pi3d shader files
    no_pictures.jpg     # Fallback image shown when no media is indexed
  html/                 # Compiled Vue SPA served by FastAPI
```

Original photos and videos are not copied into `~/.picframe`. By default,
Picframe indexes `~/Pictures`; change `model.pic_dir` in Settings if your media
library lives elsewhere.

#### Interactive Prompts
If the configuration database (`config.db3`) or media cache database (`media_cache.db3`) already exists, the CLI will interactively prompt you to either keep or delete them.

#### Force Flag
For automated environments (like Docker or CI/CD), you can bypass these prompts using the `--force` (or `-f`) flag:
```bash
picframe init --force
```
This will automatically overwrite any existing databases.

#### Database Seeding
If the configuration database is newly created or cleared, it is automatically seeded with default values. These defaults are read from `src/picframe/config/default_config.yaml`, validated against the Pydantic models, and stored in the SQLite database.

### Import Legacy `configuration.yaml`

Existing users can import a legacy `configuration.yaml` after running `picframe init`.
The import is an explicit user action: initialization creates and seeds `config.db3`
with defaults first, then the Settings UI can merge supported legacy values into that
database.

To import a legacy configuration:

1. Start Picframe and open the Settings UI.
2. Click **Import**.
3. Select the existing `configuration.yaml` file. Files ending in `.yaml` and `.yml`
   are accepted.

The Settings UI sends the file to `/api/config/import-yaml`. The backend validates the
supported runtime settings and immediately writes them to `config.db3`; after a
successful import, the Settings UI refreshes and shows the imported values.

Some legacy keys are renamed during import. For example, legacy `viewer.show_text` is
migrated to `viewer.text_overlay_format` and `viewer.show_text_enabled` unless those
next-generation keys are already present in the imported file. Obsolete or startup-only
legacy fields are ignored. In particular, `http.use_http`, `http.path`, and `http.port`
are not stored in `config.db3`; startup behavior is controlled by CLI arguments and
environment variables instead.

### CLI Parameters

The `picframe run` command accepts several parameters to override default paths and ports. These parameters take precedence over any configuration database settings.

*   `--dir`: Base directory for picframe data (default: `~/.picframe` or `PICFRAME_DIR` env var).
*   `--port`: Port for the web server (default: `9000` or `PICFRAME_PORT` env var).
*   `--config-db`: Path to config database (default: `<dir>/data/config.db3` or `PICFRAME_CONFIG_DB` env var).
*   `--media-db`: Path to media database (default: `<dir>/data/media_cache.db3` or `PICFRAME_MEDIA_DB` env var).
*   `--html-dir`: Path to frontend HTML assets (default: `<dir>/html` or `PICFRAME_HTML_DIR` env var).

*   `PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT`: Seconds the main process waits for the touch-overlay WebKitGTK worker to boot and create its IPC socket (default `20`). Only raise this for very slow machines such as a QEMU VM under software emulation; real Raspberry Pi hardware boots WebKitGTK in 1–3 s. See [Touch overlay & plugins](overlay.md) troubleshooting.

*Note: The webserver port and HTML directory path are strictly managed via CLI arguments and environment variables. They are not editable via the frontend UI to prevent connection loss and synchronization issues.*

### Web Control Plane

When `picframe run` or `picframe.service` is active, open the web UI from a
browser on the same local network:

```text
http://<picframe-host>:9000/
```

The Vue SPA is served by the FastAPI backend from `~/.picframe/html` by
default. The main views are:

*   **Remote:** playback controls, current media details, selected media
    filters, shuffle controls, display controls, current-media delete actions,
    and the Touch overlay tile dock for picking which overlay plugin is expanded
    on the frame.
*   **Appearance:** text overlays, slideshow delay/fade timing, portrait
    pair presentation, and Touch overlay behavior (display mode, auto/idle hide,
    transparency, and which overlay plugins are activated).
*   **Settings:** runtime configuration stored in `config.db3`, media/library
    paths, renderer options, MQTT, GPIO inputs, the Touch overlay master toggle
    and input devices plus per-plugin configuration, legacy YAML import, and
    maintenance actions.

The Remote play/pause button reflects the backend playback state delivered over
the live WebSocket. When pause is confirmed, the button switches to the play
icon, timed image transitions stop, and active video playback is paused until
play is sent again. Video resume continues the existing paused GStreamer
pipeline rather than restarting the clip. If pause is pressed during an image
fade or video first-frame handoff, the visible pi3d transition freezes and
continues after play; GStreamer video playback is not started from a paused
first-frame handoff until play resumes it. The frame display shows a `PAUSED`
status overlay while paused; for active videos, the status is drawn in the GTK
video window because that window sits above pi3d. Turning the display off also
pauses playback;
turning it back on resumes the slideshow. Display toggle follows the final
display power state reported by the HAL adapter.

Backend API documentation is available at:

```text
http://<picframe-host>:9000/docs
```

Live playback state, current media updates, command responses, and system
errors are synchronized through the `/ws/state` WebSocket.

#### Manual Remote Start Over SSH

On Raspberry Pi OS Lite, Picframe can be started manually from an SSH session
inside the same lightweight Wayland kiosk environment used by the optional
systemd service:

```bash
dbus-run-session -- labwc --session 'bash -lc "exec /home/pi/picframe_env/bin/picframe run --dir /home/pi/.picframe --port 9000"'
```

If the compositor logs EGL messages such as `eglQueryDeviceStringEXT` with
`EGL_BAD_PARAMETER` but Picframe renders normally, the message is compositor
startup noise rather than a Picframe playback failure. Use the `labwc`
compositor (`labwc-kiosk` is the supported default); `cage` is not supported
because it lacks the `wlr-layer-shell` protocol the touch overlay needs.

For a development checkout using the repository virtual environment and a
separate development base directory:

```bash
dbus-run-session -- labwc --session 'bash -lc "cd /home/pi/Development/picframe && exec .venv/bin/python -m picframe.main run --dir /home/pi/.picframe-dev --port 9000"'
```

`--html-dir` can usually be omitted because it defaults to `<dir>/html`, which
is populated by `picframe init`. If a development base directory has not been
initialized with frontend assets yet, point it at the checkout copy:

```bash
dbus-run-session -- labwc --session 'bash -lc "cd /home/pi/Development/picframe && exec .venv/bin/python -m picframe.main run --dir /home/pi/.picframe-dev --port 9000 --html-dir /home/pi/Development/picframe/src/picframe/html"'
```

Picframe enables `GST_V4L2_ENABLE_PROBE=1` for its GStreamer worker on
Raspberry Pi hardware when the variable is not already set, so it does not need
to be included in normal Picframe launch commands. Keep setting it explicitly
for standalone GStreamer validation commands.

### Settings UI

The Settings UI uses purpose-built editors instead of raw text fields for the
most important runtime configuration. Examples include host path pickers,
ordered text-overlay chips, token lists for extensions and CORS origins, color
pickers for matting, date pickers, sort-rule rows, a location-format builder
for geocoding, and keyboard shortcut capture.

Path pickers browse the Picframe host filesystem from the current user's home
directory only. They include shortcuts such as `~`, `~/Pictures`, `~/.picframe`,
and `~/DeletedPictures`. Attempts to browse outside the home directory,
including symlink escapes, are rejected by the backend. Media library paths may
be saved while missing so temporary NAS or mount outages do not force a reset.

Low-level options such as renderer resource paths, WebSocket rate limits, and
media extension lists are grouped under collapsed Advanced areas. Shader
selection stores the shader path without `.fs` or `.vs`; Picframe loads the
matching shader files from that basename. Settings follows a "visible means
works" rule: compatibility-only legacy fields remain importable, but are not
shown as live controls unless the running application consumes them.

Display geometry is edited as either **Fullscreen** or **Custom**. Fullscreen
saves `viewer.display_x=0`, `viewer.display_y=0`, and leaves
`viewer.display_w`/`viewer.display_h` unset. Custom mode reveals x/y/width/height;
x and y may be negative, while width and height must be positive. On Wayland
fullscreen-host sessions, applying a display geometry change rebuilds the
renderer components on the existing pi3d display surface. If a geometry or
backend change would require remapping the actual pi3d/SDL host window, Settings
saves the value but treats it as requiring a Picframe service restart.

`model.locale` is selected from the locales installed on the host (`locale -a`).
If the saved locale is not currently installed, Settings keeps it visible in the
dropdown so it is not silently lost. Reverse geocoding uses this value as the
preferred language for location lookup responses.

The clock hour mode is an explicit Settings choice, independent of
`model.locale`. The 24-hour preset stores `viewer.clock_format=%H:%M`, the
12-hour preset stores `viewer.clock_format=%-I:%M %p`, and Custom keeps the raw
strftime pattern editable for advanced layouts.

The clock overlay can optionally show a line of extra text below the time.
`viewer.clock_extra_source` selects the source:

*   **off** (default): no extra text is shown.
*   **clock_txt**: Picframe reads `/dev/shm/clock.txt` on each clock refresh
    and displays its contents. External scripts can write short status lines
    there (e.g., temperature, weather, or system messages).
*   **ui_text**: the string stored in `viewer.clock_extra_text` is shown
    directly. This is useful for static labels or manually edited status
    text from the Settings UI.

When the source is `ui_text` and `viewer.clock_extra_text` is empty, no extra
line is drawn. The extra text shares the clock font, size, opacity, and
justification settings.

Settings Apply prefers live component reloads. Renderer settings publish an
in-process renderer config update; MQTT reconnects when `mqtt.*` changes; the
media monitor reloads `pic_dir`, link-following, and media extensions; GPIO
inputs reconfigure in place; `viewer.max_software_decode_resolution`,
`viewer.video_presenter` and `viewer.video_fit_display` affect future
GStreamer video starts; and
`viewer.display_hdmi` retargets display-power commands. `viewer.display_hdmi`
defaults to `auto`, which uses the output the compositor reports (the first
enabled one, for example `DSI-2` on the Touch Display 2); an install that still
carries the old `HDMI-A-1` default on a host without that output is treated the
same way. Backend toggles
`viewer.use_glx` and `viewer.use_sdl2`, and `viewer.display_rotation`, are not
live Apply controls. When they
change, Settings shows a restart-required dialog; if `picframe.service` is
active and sudoers allows it, Picframe can save and restart the service, otherwise
it saves for a manual restart later. HTTP startup fields are managed through CLI
arguments/environment variables rather than prompting for a service restart.

`model.log_level` and `model.log_file` are live logging controls. Changing the
level updates Picframe loggers without restarting. Leaving `model.log_file`
empty disables file logging; relative file names are written under
`${PICFRAME_DATA}/logs`, and log files rotate instead of growing forever.

The **Logs** tab shows a live in-memory log stream. It connects to `/ws/logs`,
starts with the recent log buffer, then follows new log events. The UI supports
search/regular-expression filtering, level filters, pause/resume, clear, copy,
download, and auto-scroll. It does not read historical rotated log files; use
the configured log file path on disk for longer history.

Optional Basic Auth is configured in **HTTP Settings** as one of three access
scopes: **None**, **Settings, Logs and admin actions**, or **Complete website**.
The Settings/admin scope protects configuration, logs, and maintenance actions
while leaving Remote, Appearance, media APIs, and playback controls available on
the local network. The overlay touch controls (the Remote dock and the Appearance
overlay catalog) are also public under the Settings scope — including the plugin
*list* (`GET /api/overlay/plugins`) and activating/visibility toggles via the
public workflow-config controls — so a viewer can expand panels and toggle
plugins without a password (#756). Per-plugin *config* (which may carry secrets
such as the weather api key) and per-plugin *layout* remain Settings-protected;
the Settings tab fetches those on demand when you open a plugin's config/layout
editor. Complete website also protects the main UI, Remote,
Appearance, static assets, media APIs, and live web sockets. Credentials are stored as
plaintext JSON at `${PICFRAME_DATA}/basic_auth.json`; after you authenticate,
Settings shows the saved password so it can be inspected or changed. SSL and
bearer-token based REST automation are deferred; MQTT security remains the broker
username/password and optional broker TLS settings.

`viewer.display_rotation` turns the picture by 0 (the default), 90, 180 or 270
degrees using the Wayland output transform (`wlr-randr --output <name>
--transform <rotation>`), for example to stand a native portrait panel such as
the Touch Display 2 in landscape. It is applied once when Picframe starts,
before the picture renderer, video player and overlay open their windows,
because they cannot follow a live change of the screen size; changing it
therefore restarts Picframe. Picframe also writes a matching libinput
calibration matrix for touch devices into its labwc config, so taps land where
they are drawn. The touch overlay dock has a portrait/landscape button that
switches between 0 and 90 (see `docs/user/overlay.md`).

If you forget the Basic Auth password, stop Picframe if needed and delete
`${PICFRAME_DATA}/basic_auth.json`. On the next start or config reload, Picframe
falls back to `scope=none`, `username=admin`, and an empty password, so web UI
password protection is disabled and can be configured again.

Legacy settings retained only for compatibility/import are hidden from live
Settings:

*   `viewer.display_power`: replaced by HAL auto-detection plus
    `viewer.display_hdmi`.
*   `viewer.menu_text_sz` and `viewer.menu_autohide_tm`: the next-gen runtime
    does not include the old on-screen menu.
*   `model.update_interval`: watchdog-based monitoring does not poll on this
    interval.
*   `model.image_attr`: next-gen MQTT/media state publishes the full normalized
    current-media attribute payload instead of a user-selected legacy subset.
*   `http.auth`, `http.username`, and `http.password`: legacy import/API fields;
    the live UI stores Basic Auth credentials and access scope in
    `${PICFRAME_DATA}/basic_auth.json`.
*   `http.use_ssl`, `http.keyfile`, and `http.certfile`: accepted by config
    import/API models but not wired into FastAPI/Uvicorn.

The MQTT current-media sensor publishes compact state (`filename`, `layout`,
and `id`) on `media/state` and all known normalized `MediaItem` attributes on
`media/attributes`. Changing imported `model.image_attr` values does not filter
that payload.

### Remote Page

The Remote page owns the live playback controls: play/pause, next/previous,
brightness, shuffle and shuffle mode. Changing these persists the related model
values and rebuilds playback without a full service restart.

The Appearance page owns presentation controls: text-overlay toggles, slideshow
delay/fade timing, and portrait-pair presentation. Remote and Appearance use a
public allowlisted workflow configuration API so they continue to work when
Settings Basic Auth is enabled.

This fork removed upstream's Media Selection card (folder, date range,
location and tag filters) from the Remote page. The filters themselves still
work: `model.subdirectory`, `model.date_from`, `model.date_to`,
`model.location_filter` and `model.tags_filter` can still be set through the
config import or the workflow config API (`PUT /api/workflow-config`), and
the playlist honours them. Tags on the current photo are shown as plain labels.

The current media preview and map can be enlarged from the Remote page. The
fullscreen preview is frontend-only, supports portrait pairs, and does not
change playback state.

### Media Page and Recycle Bin

The **Media** page (`/library`) shows everything on the frame as a grid of
thumbnails, newest first by date taken, with All / Photos / Videos tabs. Tap a
photo or video to see a larger preview (videos play in the page) and its
details: date taken, size, length, file size, camera, location, how many times
the frame has shown it and when, and the folder it is in. **Download** saves
the original file under its own name, and **Open original** opens it in a new
tab.

**Select** lets you tap several items. **Download (N)**, next to **Cancel**,
saves them: one item downloads as itself, several come as one
`picframe-media.zip` (files are stored uncompressed, up to 500 at a time).

**Delete**, set apart below the other buttons in the details view, or **Select** followed by **Delete (N)** for
several at once, moves the files into the recycle bin after a confirmation.
They stop showing straight away; if one of them is on screen, the frame moves
on to the next item.

The recycle bin is the `model.deleted_pictures` folder (default
`~/DeletedPictures`), the same folder the "delete current" command uses. The
**Recycle bin** tab lists it with a preview of each photo. **Restore** puts a
file back in the folder it came from (or the top of `pic_dir` if that is not
known) without overwriting a newer file of the same name, and the frame picks
it up again within a few seconds. **Empty recycle bin** deletes everything in
it for good.

Files deleted from the Media page are removed for good after 30 days in the
bin. The frame checks when picframe starts and whenever the Media page deletes
or lists the bin. Files that reached the bin another way, such as the "delete
current" command or a copy by hand, are listed and can be restored, but are
only removed by emptying the bin, because nothing records when they arrived.
Where each file came from and when it was deleted is kept in a hidden
`.picframe-bin.json` in the bin folder. The bin folder must not be inside
`pic_dir`; the Media page refuses to delete if it is.

Thumbnails are made on first view and cached in
`~/.picframe/data/cache/thumbnails`. A video has a preview only after the frame
has shown it once, because the preview is the first frame the frame extracts
for its transitions.

The Media page and its API (`/api/library/...`) are protected by the Settings
password, like the Settings and Logs pages, because they can delete files.

With the touch overlay enabled, the dock's **Remove from frame** button (the
bin icon next to the playback controls) does the same for whatever is on
screen, after a confirmation: the photo or video (both photos of a portrait
pair) moves to the recycle bin with the same 30-day restore window, and the
frame shows the next item. Anyone who can touch the frame can use it.

### Software Updates

**Settings > Updates** shows the installed build and the newest commit on the
update branch, and has an **Update now** button. Nothing updates on its own:
the frame only installs when someone presses the button.

By default the frame updates from the `frame/stable` branch of
`https://github.com/BGnoinski/picframe`. Work lands on `frame/main` first;
publish it to frames by moving `frame/stable` forward:

```bash
git push origin frame/main:frame/stable
```

To update from somewhere else, for example the upstream project once these
changes are merged there, press **Change** next to **Updates from** and enter
the repository address and branch. Only `https://` addresses without a user
name or token are accepted. The branch is looked up with `git ls-remote`
before anything is saved, so a typo is reported straight away instead of on
the next update. **Use default** fills the fields with the source the frame
shipped with. The choice is stored in the `update.repo_url` and `update.branch`
config keys; an invalid saved value is ignored in favour of the default.

The frame installs whatever is on that branch, so only point it at a source
you trust. A version that does not include the updater
(`picframe/self_update.py`) is refused and rolled back before the restart,
because installing it would leave the frame with no Update button to get off
it again.

Pressing **Update now** starts a background job in its own systemd unit
(`picframe-update.service`, via `sudo -n systemd-run`), so it survives the
restart of `picframe.service`. The job:

1. looks up the commit `frame/stable` points at (`git ls-remote`) and stops if
   it is already installed;
2. saves the installed package, its `dist-info` and `~/.picframe/html` to
   `~/.picframe/update/backup`;
3. installs that commit with pip (the picframe package only; a new dependency is
   installed only if `pip check` reports one missing);
4. replaces `~/.picframe/html` with the web UI from the new package;
5. restarts picframe and waits up to three minutes for `/health` to report the
   new commit;
6. if any of 3-5 fails, puts the backup back and restarts picframe again.

The Settings page shows each step and the outcome, with the job's log
(`~/.picframe/update/update.log`). Progress is in
`~/.picframe/update/status.json`. The page needs to be reloaded after an update
to pick up the new web UI; it offers a button for that.

Requirements: picframe installed as a normal package in a virtualenv (not an
editable development checkout), `git`, and passwordless sudo for the picframe
user to run `systemd-run` and `systemctl restart picframe.service`. The Updates
API (`/api/system/update` and `/api/system/update/source`) is protected by the
Settings password. `/health` is
public under every Basic Auth scope (it reports the running version and
commit) so the update job can check the restart.

### Photos, Videos or Both

`model.media_types` chooses which kinds of media the slideshow shows: `all`
(photos and videos, the default), `images` (photos only) or `videos` (videos
only). It can be changed in three places, which all store the same setting:
the **Media Types** choice in the Playlist section of the web Settings page,
**Show** in the touchscreen Settings panel, and the photos / videos button in
the overlay dock.

The filter is applied in the media database query, alongside the folder, date,
location and tag filters. A
change applies without a restart: the playlist is rebuilt, and if the item on
screen no longer matches, playback moves on to the next matching one. When
nothing in the library matches, the frame shows the usual no-files image
(`model.no_files_img`) and logs an INFO line naming the filter, until the
choice is changed or matching media arrive.

### GPIO Hardware Inputs

Raspberry Pi GPIO inputs are configured from the Settings UI under **GPIO Inputs**.
These mappings are stored in `config.db3` as `hardware_inputs`.

Pins use BCM numbering. Each input has a label, a device type, a BCM pin, and
one or more action mappings:

*   **Button** inputs support `pressed` and `released`.
*   **PIR** inputs support `motion_detected` and `no_motion`.

PIR inputs can also set a no-motion delay in seconds. A value of `0` runs the
`no_motion` command immediately. A value such as `900` waits 15 minutes before
running it; a new `motion_detected` event cancels the pending no-motion command.
When hardware input monitoring starts or reloads, Picframe starts the same
delayed `no_motion` timer for configured PIR inputs so a quiet room after boot
can still turn the display off.

The backend validates mappings before saving. Duplicate pins, unsupported input
types, invalid actions, and commands that require payloads are rejected. GPIO
commands are limited to payload-free commands such as playback, display power,
text overlay refresh/toggle, reboot, shutdown, and stop. For PIR-based screen
control, use `DISPLAY_ON` for motion and `DISPLAY_OFF` for no motion; `WAKE`
and `SLEEP` are not GPIO actions in the next-gen runtime.

Changing an input between **Button** and **PIR** replaces the stored mapping for
that input type. Stale type-specific actions, for example old PIR
`motion_detected` / `no_motion` actions after switching to a button, are removed
when Settings saves `hardware_inputs`.

Hardware input changes are applied at runtime after saving Settings. Picframe
does not need to be restarted for a changed GPIO mapping.

### Geocoding Configuration (`key_list`)

The `model.key_list` configuration parameter dictates how raw address data from the Nominatim reverse geocoding service is formatted into a human-readable location string.

In the Settings UI this is edited as **Location format**. Each visible part is
one output component, and the chips inside that part are fallback choices in
priority order. Presets such as Default, Detailed, City/Region/Country, and
City/Country write the same nested `model.key_list` structure shown below.

#### Structure Requirement: List of Lists
This parameter **must** be structured strictly as a list of lists (e.g., `[["tourism", "amenity"], ["city", "town", "village"], ["country"]]`).

Each inner list represents a single "slot" or component in the final comma-separated location string. The items within an inner list define **prioritized fallback options** for that slot.

**Example Default Configuration:**
```json
[
    ["tourism", "amenity", "isolated_dwelling"],
    ["suburb", "village"],
    ["city", "county"],
    ["region", "state", "province"],
    ["country"]
]
```

**How it works:**
1. The system evaluates the first inner list: `["tourism", "amenity", "isolated_dwelling"]`.
2. It checks the Nominatim response for the key `tourism`. If found, it adds the value to the location string and **stops checking** the rest of this inner list.
3. If `tourism` is not found, it checks for `amenity`, and so on.
4. It then moves to the next inner list (`["suburb", "village"]`) and repeats the process.

This nested structure prevents redundant output (like "Berlin, Berlin" if Nominatim returns both a `city` and a `county` key for the same location) by acting as an `OR` condition within the group and an `AND` condition between groups.

#### Available Nominatim Keys
You can customize the `key_list` using any of the standard address keys returned by Nominatim. Common keys include:

*   **Points of Interest:** `tourism`, `amenity`, `historic`, `leisure`, `shop`, `office`, `building`
*   **Specific Locations:** `isolated_dwelling`, `farm`, `house_number`, `road`, `pedestrian`, `square`
*   **Neighborhoods/Localities:** `suburb`, `village`, `hamlet`, `town`, `city_district`, `borough`, `quarter`, `neighbourhood`
*   **Municipalities:** `city`, `town`, `municipality`, `county`, `local_administrative_area`
*   **Regions:** `region`, `state`, `province`, `state_district`
*   **National:** `country`, `country_code`
*   **Postal:** `postcode`

### Remote Shuffle Modes

Shuffle has two separate settings. `model.shuffle` turns shuffle on or off,
and `model.shuffle_mode` selects how shuffled playback is ordered.

*   **Random** (`random`) is the default mode and uses the normal random
    order.
*   **Fewer repeats** uses the existing `last_displayed` history in
    `media_cache.db3` to prefer items that have not been shown recently near
    the front of the next shuffled order.
*   **Age weighted** uses Efraimidis–Spirakis weighted reservoir sampling with
    file age as the weight, so newer media surface more often without becoming
    a strict chronological sort. Two tuning parameters apply only to this mode:

    *   `model.recency_half_life_days` (default `365`) controls how fast the
        recency bias decays; smaller values bias more strongly toward newer
        media.
    *   `model.sample_limit` (default empty / `0` = unlimited) optionally keeps
        only the first N rows after the weighted sort, forcing more frequent
        reshuffles on large libraries.

Changing either setting through Remote rebuilds playback immediately. The
selected mode is persisted, but it only affects playback while shuffle is
enabled. If `model.shuffle_mode` is missing or invalid, Picframe falls back to
`random`.

#### Resuming non-shuffled playback

When shuffle is **off**, Picframe remembers where it was. After each displayed
item it writes that item's media id to `model.resume_media_id` in
`config.db3`, and on the next start it resumes playback at the item *after* the
last one shown. The marker is only read and written while shuffle is off —
shuffled order is not stable across restarts, so a marker would be meaningless,
and shuffle never resumes. If the marked item is no longer in the playlist
(e.g. it was deleted or filtered out), playback simply starts from the
beginning.

#### Restart playlist / Reshuffle now

The Remote shuffle dropdown has a divided action row at the bottom that
restarts the current playlist from the beginning with a single command
(`RESTART_PLAYLIST`). Its label adapts to the active mode:

*   **Restart playlist** while shuffle is off — clears the resume marker and
    plays the first item in order.
*   **Reshuffle now** while shuffle is on — rebuilds a fresh shuffled order
    and plays the first item.

### Media Ingest

Media ingest moves new files into the library without copying them into
`model.pic_dir` by hand. It is off by default; set `model.ingest_enabled` to
`true` to start it.

*   Copy photos and videos into `model.ingest_dir` (default
    `~/.picframe/incoming`). A file is picked up once its size stops changing,
    so slow copies and uploads are not processed half-written. Hidden files and
    `*.part` files are ignored.
*   Photos with an extension in `model.image_extensions` (including HEIC) are
    moved into `pic_dir/<model.ingest_subdir>` (default `uploads`) unchanged.
*   Videos are checked against the same per-model hardware decode limits the
    video player uses. Videos that already play through the hardware path, or
    fit the software decode limit (`viewer.max_software_decode_resolution`),
    are moved unchanged. Everything else is transcoded with ffmpeg first:
    HEVC on boards that hardware decode it (Pi 4 and Pi 5), otherwise H.264,
    scaled to fit the board's decode limit and `model.ingest_max_resolution`
    (default `1920x1080`), in an MP4 container.
*   HDR (HLG/PQ) and 10-bit video, which is what recent phones record by
    default, is always transcoded to 8-bit SDR so it presents correctly.
    Rotation, creation time, and location metadata are kept.
*   Files that cannot be used are moved to `model.ingest_failed_dir` (default
    `~/.picframe/ingest-failed`) instead of being deleted, and the reason is
    logged. A file that hits an unexpected error, such as a full disk, is
    retried three times before it is moved there. If `ffmpeg` or `ffprobe` is
    missing, videos stay queued until it is installed.

The **Upload** page in the web control plane (`/upload`) sends photos and
videos straight from a phone or computer browser. On phones the file picker
opens the camera roll. Uploads are saved into `model.ingest_dir` and the page
then lists the files still in progress: processing first, then paused (the
line under the name says why: the CPU is hot, or a video is playing), then
waiting, then any that failed, with the reason. Finished files are not listed
one by one; a single line counts how many have been added to the frame. A batch is only queued once every file
in it has been saved, so a failed upload can simply be tried again. File names
longer than 200 bytes or containing control characters are rejected; rename
the file and upload it again. The page and its endpoints
(`POST /api/ingest/upload`, `GET /api/ingest/jobs`) follow the Basic Auth scope
like Remote: open under the `settings` scope and protected under `site`. To
require the password for uploads while keeping Remote open, use the `settings`
scope and turn on `model.ingest_upload_auth`; the page then shows a sign-in
button that opens the browser's password prompt. With the `none` scope there is
no password, so the option has no effect. The ingest settings are under
Settings > Model > Uploads and media ingest.

Transcoding runs one file at a time at low priority using `ffmpeg`, which the
installer already provides. On a Raspberry Pi it is CPU-bound: expect several
minutes per minute of video. Before each job the worker waits until the CPU is below
`model.ingest_pause_temperature` (default `75.0` degrees Celsius); during a job
ffmpeg is paused at that temperature and resumed once the CPU cools to
`model.ingest_resume_temperature` (default `65.0`).

Transcoding also waits while a video is on screen and playing, because ffmpeg
and video playback compete for the same CPU cores and memory bandwidth and the
video stutters. The job continues once the frame moves on to a photo or playback
is paused. With the Show filter set to videos only, uploads that need
transcoding therefore only make progress while playback is paused.

Photos are filed before videos, whatever order they were uploaded in, so a
large batch of photos appears on the frame within moments even while videos
from the same upload are still waiting for their transcode.

### Display Schedule

Picframe can turn the display off at night and back on in the morning. Set
`viewer.display_schedule_enabled` to `true` and choose `viewer.display_off_time`
and `viewer.display_on_time` as local `HH:MM` times (defaults `22:00` and
`07:00`). Periods that cross midnight work as expected, and equal times leave
the display on. The controls are in Settings next to the display output, and
on the frame's own Settings panel (gear icon in the dock).

The schedule uses the same display power path as Remote, MQTT, and GPIO
inputs: the display is blanked (see Display Sleep and Tap to Wake below) and
playback pauses until the display is turned back on. A display turned on
during the off hours, by a tap on the screen or from Remote, goes back off
after `viewer.display_wake_timeout` seconds (default 300; the Settings pages
offer 5 minutes, 30 minutes, 1 hour, or disabled). With the timeout disabled
(`0`) it stays on until the next scheduled off time, as the schedule otherwise
only acts at the scheduled times. When the schedule is enabled, including at
startup, the current scheduled state is applied once, so a frame started at
night turns its display off. If the display does not change, for example
because the screen was not ready yet at boot, the schedule tries again on its
next few checks.

### Time Zone

The clock and the display schedule follow the frame's system time zone.
Settings > Display > **Time zone** shows it and changes it straight away, with
`timedatectl set-timezone`. When the page is opened on a phone or computer set
to a different zone, a **Use this device's time zone** button sets the frame to
match it in one tap.

Changing the zone is a privileged call. The installer lets the Picframe user
make it without a password through the same polkit rule it adds for Wi-Fi
(`/etc/polkit-1/rules.d/50-picframe-network.rules`, action
`org.freedesktop.timedate1.set-timezone`). A frame installed before that rule
existed reports that it is not allowed to change the time zone; re-run the
installer, or set the zone once with `sudo timedatectl set-timezone <Zone>`.
The page and its API (`/api/system/timezone`) are protected by the Settings
password.

### Display Brightness

Remote has a brightness slider, and with the touch overlay enabled the dock
has one too: the sun button opens a slider that starts at the screen's current
level and changes it as it moves. The dock slider stops at 5% so the screen
cannot be turned all the way dark by accident; use Display Off for that. On a
display with a backlight (such as the Touch Display 2) brightness is set with
`brightnessctl`; on an HDMI monitor it is set with `ddcutil` when the monitor
supports it, and the dock slider then starts at 100% because the monitor's
level is not read back.

### Display Sleep and Tap to Wake

`viewer.display_sleep` (Settings, next to the display output) chooses what
"display off" does:

- `backlight` turns only the backlight off with `brightnessctl`. The screen
  looks off and the backlight, the part that wears, is off, but the output
  keeps running, so a touch screen still reports taps. A tap wakes the display
  and does nothing else: while the screen is dark Picframe takes the touch
  screen for itself (an evdev grab), so the tap cannot press a button or change
  the photo behind the black, and it hands the touch screen back once the
  finger lifts. The display comes back at the brightness it had; a brightness
  change made while it is dark is applied when it wakes.
- `output` switches the whole output off with `wlr-randr`, as before. On the
  Touch Display 2 that also powers the touch panel down, so only a mouse, a
  keyboard, the schedule, Remote, MQTT or GPIO can wake it.
- `auto` (the default) uses `backlight` when the display has a backlight under
  `/sys/class/backlight` and `brightnessctl` is installed, as on the Touch
  Display 2, and `output` otherwise, for example on an HDMI monitor.

If turning the backlight off fails, Picframe switches the output off instead.
Touch only wakes the display while `touch` is in
`overlay.enabled_input_types` (it is by default). The change applies the next
time the display is turned off.

### Wi-Fi

Settings > Http > Wi-Fi shows the frame's current connection and can join a
Wi-Fi network: scan, pick a network, enter its password, and connect. The
network is saved and used again after a reboot. While connected it also lists
the addresses other devices can use to open the frame: its `.local` name when
`avahi-daemon` is running, and its IP address. The section and its
endpoints (`/api/network/...`) are protected under both the `settings` and
`site` Basic Auth scopes.

*   Networking is changed through NetworkManager's `nmcli`, which Raspberry Pi
    OS Bookworm and later use by default. On hosts without `nmcli` the
    section reports that network management is unavailable.
*   The user running Picframe needs NetworkManager permission to scan for,
    add and activate connections. A boot service has no login session, so
    polkit would otherwise ask for a password. The installer grants this with
    `/etc/polkit-1/rules.d/50-picframe-network.rules`, which covers only the
    Picframe user and only the NetworkManager Wi-Fi actions. On a manual
    install, add an equivalent rule if connecting fails with a permission
    error.
*   The password is passed to `nmcli` on its command line, so it is briefly
    visible to other local users in the process list while connecting.
*   If the browser reaches the frame over Wi-Fi, it may lose the connection
    while the frame switches networks. Reconnect to the new network afterwards;
    the page says so when the frame stops answering mid-switch.
*   The connect endpoint refuses requests sent by a web page on another host,
    so an ordinary site open in someone's browser cannot move the frame to
    another network. This is not a substitute for a password: use the
    `settings` or `site` Basic Auth scope if other people on the network
    should not change the frame's Wi-Fi.

On a touchscreen frame with the touch overlay enabled, the built-in **Wi-Fi**
overlay plugin does the same from the frame itself: activate it under
Appearance > Touch Overlay, tap its dock icon, pick a network and type the
password on the on-screen keyboard. See the Touch Overlay & Plugins guide.

For a frame that will be set up somewhere else, the simplest path is to enter
the destination Wi-Fi in Raspberry Pi Imager when writing the SD card. For
first-time setup with no known network, a captive-portal tool such as
`comitup` can be installed at the OS level: it starts a temporary hotspot when
no saved network is reachable and offers a setup page from a phone. It is
independent of Picframe.

### Web Address Panel

The built-in **Web Address** overlay plugin shows the frame's web address as a
QR code in the top-left corner, opposite the clock, so a phone can open the
Remote, Upload and Settings pages by scanning it. It is on by default and has
no dock icon: it shows whenever the dock is up (a tap on the frame) and fades
with it. It uses the frame's IP address
and web port, checks the network about once a minute, and asks for Wi-Fi when
the frame is not connected. Frames set up before the panel existed get it
turned on by a one-time config migration. Move or resize it like any other
panel under Settings > Touch Overlay.

### Touchscreen Settings Panel

With the touch overlay enabled, the built-in **Settings** overlay plugin (the
gear icon in the dock, on by default) changes a few settings from the frame
itself: how often pictures change (`model.time_delay`, from a list of presets),
whether to show photos, videos or both (`model.media_types`), picture fit
(whole picture with blurred edges, fill and crop, or mat frame),
the clock's 12- or 24-hour format, turning the screen off at night
(`viewer.display_schedule_enabled`, with its off and on times and how long a
screen woken at night stays on), photo uploads (`model.ingest_enabled`), and
the web password. Changes apply straight away, through the same path as the
web Settings page.

The web password is the same Basic Auth password the web Settings page edits,
stored in `basic_auth.json` in the data directory. Setting it from the frame
turns protection on for the Settings page if it was off, and keeps the scope
if it was on; turning it off also removes the stored password. Anyone who can
touch the frame can change it. See the Touch Overlay & Plugins guide.

### Home Assistant / MQTT

MQTT is optional. When `mqtt.use_mqtt` is enabled, the next-generation runtime
connects to the configured broker and publishes Home Assistant discovery
entities for playback, display power, brightness, selected configuration
values, current media state, and host reboot/shutdown.

Deleting current media from Home Assistant uses explicit target buttons:
**delete current / left**, **delete right**, and **delete both**. For single
media, only the current/left action deletes the active file; right/both are
reserved for portrait pairs and are rejected or ignored if the current display
is not a pair.

**Purge Media Database** and **Clear Image Cache** are not exposed over MQTT.
They remain Settings/UI and REST maintenance actions so generated-cache cleanup
and database purging stay deliberate.

### Network & Security Configuration

#### CORS (Cross-Origin Resource Sharing)
The API's CORS policy is managed via the `cors_allowed_origins` parameter within the `http` section of the configuration. This setting dictates which external domains are permitted to make requests to the Picframe API from a web browser.

*   **Type:** List of strings
*   **Default:** `["*"]` (Allows requests from any origin)
*   **Location:** `http.cors_allowed_origins`

**Security Note:** The default `["*"]` is permissive to ensure out-of-the-box compatibility on local networks. If you expose your Picframe API to the internet or want to strictly lock down access, you should update this setting via the Web UI or SQLite database to explicitly list your allowed domains (e.g., `["http://localhost:5173", "https://my-picframe.example.com"]`).

### Maintenance Actions

The Settings danger zone exposes maintenance actions that intentionally affect
different kinds of state:

*   **Purge Media Database** removes `media_cache.db3` rows for original media
    files that no longer exist on disk. It does not clear generated cache files
    and does not delete photos or videos.
*   **Clear Image Cache** removes generated artifacts under the managed runtime
    cache directory, including video transition frames. The next playback or
    indexing pass can regenerate those files when needed. It never deletes
    original media files. Video transition-frame cache entries also regenerate
    automatically when source video, display size, background, matting, or
    edge-fill settings change, and when their sidecar metadata is missing the
    current video placement geometry.

Deleting the current media item from the Remote remains separate from both
maintenance actions; it moves the selected original media file to the
configured deleted-media location and removes that media row from
`media_cache.db3`.

Temporarily missing files are handled differently from user deletes. If a file
is unavailable during playback, for example because an NAS mount is temporarily
down, Picframe marks the row inactive and skips it. A later scan reactivates
and refreshes the row when the file exists again. Only **Purge Media Database**
hard-deletes rows for files that are still missing on disk.

Display statistics (`displayed_count` and `last_displayed`) are stored in
`media_cache.db3`, survive normal restarts, and are preserved when unchanged
or changed files are reindexed. Manually deleting `media_cache.db3` rebuilds
the media cache from scratch and resets those statistics.

Large libraries are selected through indexed `media_cache.db3` queries. Folder
scopes, common date ordering, and locale-aware resolved locations are indexed,
and Remote's selected-media count avoids resolved-location work unless the
current filters include a location expression.

When images or videos are indexed, Picframe extracts the date from EXIF
metadata (images) or the creation date (videos). If no date is found in the
media metadata, Picframe falls back to the file's last-modified timestamp at
indexing time so the media cache always has a valid `exif_datetime` value. This
keeps date-range filters in Remote working for all media, including scanned
images or video clips that lack embedded dates.

When `model.portrait_pairs` is enabled from Appearance, portrait image pairs
are displayed as one slideshow slot with two original image files. Videos are
never paired and always remain fullscreen. In Remote, pair metadata can be
switched between the left and right image. Deleting a portrait pair opens a
choice to delete the left image, the right image, or both.
Portrait-pair detection uses indexed image orientation metadata. During
unpublished next-gen development, deleting and rebuilding `media_cache.db3` is
acceptable after changing portrait-detection behavior.

By default a new install shows each whole picture and fills the space it leaves
with a blurred, zoomed copy of the same picture (`viewer.fit: true`,
`viewer.blur_edges: true`, `viewer.mat_images: false`). To crop pictures so
they fill the screen, turn `fit` and `blur_edges` off. To frame pictures with a
mat instead, turn `blur_edges` off and set `mat_images` back to `0.01` (the
earlier default): blurred edges take priority over mats when both are on.
The touchscreen Settings panel offers these three choices under Picture fit.

Viewer matting settings apply during image rendering only. When
`viewer.mat_images` enables matting, Picframe loads the image with EXIF
orientation applied, optionally wraps single images or image-only portrait
pairs with the configured mat style, and then creates the pi3d texture. Videos
are not processed frame-by-frame for matting during live playback. However,
cached video first/last transition frames can use the same matting and edge
settings to keep the image-to-video handoff visually consistent. Original
media files are never modified.

Video playback support depends on the host hardware, GStreamer plugins, and
display session. Picframe targets Raspberry Pi 5, Pi 4, Pi 3, Zero 2 W, and
Zero-class boards with model-aware H.264/HEVC hardware decode limits. The
official model envelopes and the current Raspberry Pi 4/labwc validation matrix
are recorded in [Video format validation](video-format-validation.md), including
known-good H.264/HEVC files and guarded HEVC Main10/HDR MOV files. The same
page also records VLC comparison results from issue #680. VLC is only a
diagnostic reference there; Picframe's next-generation runtime continues to use
GStreamer.

On Wayland, Picframe presents video through `waylandsink` by default
(`viewer.video_presenter: wayland`). Decoded frames go straight to the
compositor, which gives smooth hardware playback on a Raspberry Pi 5. The video
is always shown fullscreen, phone clips with a rotation tag are shown upright,
and videos that do not fill the screen get plain black bars: there is no blurred
backdrop and no `PAUSED` label over the video. `viewer.video_fit_display`
stretches the video to fill the screen instead.

Set `viewer.video_presenter` to `gtk` to use the older GTK4 window described
next, which supports the blurred backdrop, custom display rectangles and the
pause label but plays HEVC far more slowly. Picframe also uses the GTK4 window
when Wayland or `waylandsink` is not available.

With the GTK presenter, Picframe hosts video playback in a borderless GTK4
window using `gtk4paintablesink`; GTK4 presentation is required. Raspberry Pi/labwc uses a
transparent fixed GTK4 host for fullscreen plain videos so pause status can be
drawn above the live video. Inset or custom video rectangles use an opaque
fixed host, with the cached first frame behind the live paintable when a
sidecar backdrop is available and `viewer.background` as fallback. GNOME/VM
uses an opaque fullscreen GTK4 host colored from `viewer.background` so desktop
shell UI cannot show through. The GTK host covers the configured pi3d display
rectangle (`viewer.display_x`, `viewer.display_y`, `viewer.display_w`, and
`viewer.display_h`) or fullscreen window. When Picframe has a valid cached
transition-frame sidecar, the live video paintable is placed at the sidecar's
visible video-opening rectangle so the video matches the intended opening
inside mats, solid bars, edge fill, or blurred backdrops. If GTK4 or
`gtk4paintablesink` is unavailable, Picframe reports a video presentation
system error instead of using a legacy sink fallback.

When the display rectangle is effectively fullscreen, Picframe makes the GTK
video window fullscreen as well; this is the preferred path under labwc.
For custom non-fullscreen geometry, the installer-provisioned
`labwc-kiosk` mode uses a Picframe-owned labwc configuration under
`~/.picframe/labwc` to suppress server-side decorations and to place the pi3d
window with the configured `viewer.display_x`, `viewer.display_y`,
`viewer.display_w`, and `viewer.display_h` rectangle. Picframe rewrites this
labwc configuration when the renderer starts so the compositor sees the current
runtime configuration before the pi3d window is mapped.
Picframe also hides the mouse cursor on the GTK video surface during playback.

Video transition frames are generated during indexing/cache work, not at EOS
runtime. The first transition frame is the first decoded video frame and is
shown as a short title card before video playback starts. If text overlay is
enabled and produces text for the video, Picframe keeps that text visible for
`viewer.show_text_tm`, fades it out, redraws clean image frames, and then starts
the video. Manual next/previous navigation uses the same first-frame handoff as
timed playback. If no overlay text is shown, video start remains immediate
after the first-frame transition.

The `viewer.show_text_on_video` setting (default `False`) controls whether the
metadata text overlay is shown for video media. When `False`, the playback
engine suppresses only the metadata text overlay for video handoffs so
GStreamer starts immediately without waiting for the `show_text_tm` fade-out;
the clock overlay and status overlays are preserved. When `True`, video
title-card text behaves like still-image text: the text fades in, remains
visible for `viewer.show_text_tm`, fades out, and clean redraw frames drain
before GStreamer starts. This setting is available in the Appearance tab under
text overlay controls.

The final transition frame is taken by
seeking near the end of the video and decoding a short tail window through EOS,
which makes the cached last frame match the actual video handoff more closely
than sampling a fixed duration offset.

Video transition frames honor the viewer edge-fill settings used by still
images. With `viewer.blur_edges` enabled, the cached first/last frames are
display-sized composites with blurred image fill behind the contained video
frame. With blur disabled, `viewer.edge_alpha` blends image-derived edge fill
with `viewer.background`; set `edge_alpha` to `0.0` for solid background bars.
The generated sidecar records the visible video-opening rectangle within that
frame, and live playback uses the same rectangle for the video window so
shadows, mats, bars, blurred fill, and edge fill remain outside the live video
content. Beveled mat artwork can visually overlap the cached transition frame,
so Picframe intentionally insets the live video window to keep those shadows
visible. In video cached first/last frames only, source-influenced pixels
outside that live video opening are rendered from a black source so the gap does
not show a frozen video edge. Still images keep their normal matting behavior.
When a cached frame contains matting, blur, or image-derived edge fill,
Picframe uses that cached first frame as the GTK video backdrop so the
bars around live video match the pi3d title-card handoff, including on
Raspberry Pi/labwc where plain live-video host regions remain transparent.

The web Remote also uses cached video first frames, but only as lightweight
browser posters. The normal Remote preview does not load the full video file;
if no poster has been cached yet, it shows a video placeholder instead. Use the
preview play button or expand action to open the media view. In that expanded
view, the browser uses native video playback with metadata preload and HTTP
byte-range streaming. Browser playback is best-effort and depends on the
browser's supported codecs, while Picframe's on-frame GStreamer playback
remains the authoritative slideshow path.

Hardware playback is selected only when the Raspberry Pi model is known to
support the codec at the stream resolution/framerate and GStreamer exposes a
matching V4L2 decoder. Unknown, unsupported, over-limit, or missing-decoder
paths are allowed to fall back to software only within
`viewer.max_software_decode_resolution`; larger files are skipped with an
`unsupported_media` warning so the slideshow can continue.

On Raspberry Pi, GStreamer may only expose V4L2 hardware decoder elements after
probing is enabled. Picframe enables this for its GStreamer worker on Pi
hardware. For standalone target validation outside Picframe, launch the
validation command with `GST_V4L2_ENABLE_PROBE=1`.

Manual SSH start examples are listed in [Manual Remote Start Over SSH](#manual-remote-start-over-ssh).

---

## Part 2: Extended Developer Guidelines & System Setup

This section defines the foundational structures and system permissions required for developing, testing, and deploying Picframe.

### Developer Architecture: Media Monitoring

Media monitoring follows the clean-architecture boundary used elsewhere in the
next-gen code. The core layer defines the media-monitor port and consumes
`FileChangeEvent` DTOs; watchdog is only the infrastructure implementation.

*   Core services depend on `IMediaMonitor`, not watchdog classes.
*   `WatchdogMediaMonitor` translates create, modify, delete, and move
    notifications into `FileChangeEvent`s.
*   Differential sync publishes core events directly for discovered media
    files; the indexer decides whether each file is new, changed, restored, or
    unchanged.
*   Runtime wiring belongs in the composition root (`main.py`).

### Developer Architecture: Media Ingest

`MediaIngestService` (`core/services/media_ingest.py`) is a background worker
that polls `model.ingest_dir`, decides what to do with each finished file, and
publishes it into the library. It never writes into `pic_dir` directly: output
goes to a hidden `.part` file in the destination directory and is renamed into
place, so the media monitor only ever sees complete files.

*   `MediaIngestPlanner` maps ffprobe output onto `VideoStreamFacts` and asks
    `PlaybackPolicy` for a decision, with decoder availability assumed. A
    `skip` decision, HDR, or a high bit depth means transcode; anything else
    is moved unchanged. The transcode target comes from
    `RPI_HARDWARE_DECODE_LIMITS`, so ingest and playback share one per-model
    envelope.
*   `core/utils/video_transcoder.py` builds the ffmpeg command. It keeps the
    coded orientation (`-noautorotate`) so portrait video stays within the
    landscape decode limit, carries rotation as metadata, and never upscales.
*   CPU temperature comes from the `IThermalSensor` HAL port.
    `LinuxThermalSensor` reads `/sys/class/thermal`; `MockThermalSensor` covers
    non-Linux hosts and tests.

### Developer Architecture: MQTT And Legacy Runtime Cleanup

Home Assistant MQTT support is implemented as an infrastructure adapter. It
uses the event bus for commands, the config repository for runtime settings,
and `StateTrackerService` / `ISystemStateQuery` for state snapshots. It must
not depend on legacy controller, model, viewer, or runtime modules.

The legacy query-parameter HTTP interface, VLC/SDL video runtime, old
controller/model/start entry path, and old pi3d menu/touch UI are not part of
the next-generation public runtime. FastAPI/WebSocket is the web control plane;
GStreamer is the video runtime; HAL adapters cover hardware input.

### Development Environment & System Setup

To develop, test, and deploy Picframe, specific system packages are required depending on the host OS. The provided `docs/user/install_picframe.sh` script automates this process, including dynamic hardware probing for optimal video playback.

#### Automated Hardware Probing and Video Acceleration

The installation script now includes intelligent hardware probing to ensure GStreamer utilizes the best available video decoding method:

1.  **Architecture Detection:** The script detects if it's running on ARM (Raspberry Pi) or x86/x86_64.
2.  **Virtual Machine Detection:** It checks if the environment is a Virtual Machine (using `systemd-detect-virt`).
3.  **Dynamic Dependency Installation:**
    *   **Raspberry Pi (ARM):** Installs `gstreamer1.0-gl` for GL presentation. V4L2 decoder elements are provided by the standard `gstreamer1.0-plugins-good` and `gstreamer1.0-plugins-bad` packages installed by the base dependency set.
    *   **Bare-Metal Linux (x86/x86_64):** Uses `lspci` to identify the GPU vendor (Intel, AMD, or NVIDIA) and installs the corresponding VA-API drivers (e.g., `intel-media-va-driver-non-free`, `mesa-va-drivers`, `vdpau-driver-all`) alongside `gstreamer1.0-vaapi` and `vainfo`.
    *   **Virtual Machines:** Installs generic `gstreamer1.0-vaapi` support, though hardware acceleration is often limited without GPU passthrough.

#### GStreamer Fallback Mechanism

Picframe's video renderer is designed to be resilient. If hardware-accelerated decoding (via VA-API, V4L2, etc.) is unavailable or fails to initialize (e.g., in a VM without GPU passthrough or if specific plugins are missing), GStreamer's `autoplug-select` mechanism will automatically fall back to software decoding.

To support this fallback, the installation script always installs `gstreamer1.0-libav`, which provides robust software decoders for formats like H.265/HEVC. While software decoding consumes more CPU resources, it ensures video playback remains functional across diverse environments.

#### Manual Installation (Ubuntu / Debian)
If you prefer to install dependencies manually for headless testing or windowed SDL2 rendering:
```bash
sudo apt-get update
sudo apt-get install -y libsdl2-dev libegl1-mesa-dev libgles2-mesa-dev xvfb gstreamer1.0-libav gstreamer1.0-vaapi vainfo
```
*(Note: `xvfb` is used for headless automated testing of OpenGL contexts. `gstreamer1.0-libav` provides software decoders. `gstreamer1.0-vaapi` and `vainfo` provide hardware acceleration support via VA-API).*

#### Manual Installation (Raspberry Pi)
```bash
sudo apt-get update
sudo apt-get install -y \
  build-essential ca-certificates labwc dbus-user-session git locales \
  python3 python3-dev python3-gi python3-gst-1.0 python3-pip python3-venv sudo \
  libsdl2-dev libegl1-mesa-dev libgles2-mesa-dev \
  gir1.2-gst-plugins-base-1.0 gir1.2-gstreamer-1.0 gir1.2-gtk-4.0 mesa-utils \
  libheif1 libheif-dev libjpeg-dev libopenjp2-7 libtiff6 zlib1g-dev \
  wlr-randr ddcutil brightnessctl i2c-tools seatd \
  gstreamer1.0-tools gstreamer1.0-libav \
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-gtk4 \
  gstreamer1.0-gl
```
*(Note: `gstreamer1.0-gl` supports GL presentation. Raspberry Pi V4L2 decoder elements come from the standard GStreamer plugin packages above, especially `gstreamer1.0-plugins-good` and `gstreamer1.0-plugins-bad`).*
`gir1.2-gtk-4.0` and `gstreamer1.0-gtk4` are required for Picframe's GTK-backed
Wayland video handoff.

When using a Python virtual environment with Debian/Raspberry Pi OS
GStreamer bindings, create it with system site packages so `import gi`,
`Gst`, and `GstPbutils` are visible:

```bash
python3 -m venv --system-site-packages ~/picframe_env
```

**Note on Display Power Management:**
`wlr-randr` is required for turning the display on and off under Wayland. It is not always installed by default on Raspberry Pi OS and must be explicitly installed.

To allow the application to control display brightness without root privileges, ensure the user running the application is added to the appropriate groups:
```bash
sudo usermod -aG i2c $USER    # For ddcutil (external HDMI/DP monitors)
sudo usermod -aG video $USER  # For brightnessctl (internal DSI/eDP displays)
sudo usermod -aG render $USER # For DRM/KMS access
```

Picframe uses `brightnessctl` automatically for internal display outputs such
as `DSI-1` or `eDP-1`. HDMI/DP outputs use `ddcutil` only after Picframe can
verify that VCP brightness control (`ddcutil getvcp 10`) works. If the monitor,
cable, I2C permissions, or DDC/CI settings do not support brightness, Picframe
reports the captured command output in the Logs tab and does not keep sending
the same failing hardware command. Some external monitors expose only a limited
brightness range; setting brightness to 0% may not make the panel black. Use
the display power button when you need the display to go fully dark.

**Note on System Power Management (Critical):**
To allow the application to reboot, shut down, or restart `picframe.service`
without prompting for a password, you must configure `sudo` or `polkit` for the
user running the application. The `LinuxSystemManager` relies on these
permissions to function correctly without interactive prompts.

For `sudo` (visudo):
```bash
# Add the following lines to /etc/sudoers (using visudo)
# Replace 'pi' with the actual username running the application
Cmnd_Alias PICFRAME_POWER = /usr/sbin/reboot, /sbin/reboot, /usr/sbin/shutdown -h now, /sbin/shutdown -h now, /usr/bin/systemctl reboot, /usr/bin/systemctl poweroff, /usr/bin/systemctl restart picframe.service, /bin/systemctl restart picframe.service
pi ALL=(root) NOPASSWD: PICFRAME_POWER
```

Alternatively, you can dynamically create a drop-in file in `/etc/sudoers.d/` for the current user:
```bash
sudo tee /etc/sudoers.d/picframe-power >/dev/null <<EOF
# Managed by Picframe installer.
Cmnd_Alias PICFRAME_POWER = /usr/sbin/reboot, /sbin/reboot, /usr/sbin/shutdown -h now, /sbin/shutdown -h now, /usr/bin/systemctl reboot, /usr/bin/systemctl poweroff, /usr/bin/systemctl restart picframe.service, /bin/systemctl restart picframe.service
$USER ALL=(root) NOPASSWD: PICFRAME_POWER
EOF
sudo visudo -cf /etc/sudoers.d/picframe-power
sudo chmod 0440 /etc/sudoers.d/picframe-power
```

Picframe runs these commands through `sudo -n`, so missing permissions fail
immediately instead of hanging on a password prompt.

**Note on Virtual Machine Development:**
Hardware-level display tools (`ddcutil`, `brightnessctl`, `wlr-randr`) will not function correctly within an Ubuntu Virtual Machine because hypervisors do not emulate physical I2C, PWM, or DRM interfaces. For local VM development, the application must use the `MockDisplayPower` adapter. Furthermore, hardware-accelerated video decoding may be limited or unavailable in a VM unless GPU passthrough is configured.

### Developer Guide: Adding Configuration Keys

To add a new configuration key, you must update three locations to ensure the frontend, backend validation, and database seeding remain synchronized:

1.  **Frontend Schema (`frontend/src/configSchema.json`)**:
    Add the new key and its type to the appropriate section. This dictates how the Vue.js frontend renders the input field.

2.  **Backend Baseline (`src/picframe/config/default_config.yaml`)**:
    Add the new key with its default value. This file acts as the single source of truth for factory resets and initial database seeding.

3.  **Backend Validation (`src/picframe/api/models.py`)**:
    Add the new key to the corresponding Pydantic model (e.g., `ViewerConfig`, `ModelConfig`). Ensure you provide a default value (e.g., `my_new_key: int = 10`) so that validation passes even if the key is missing from an older database.

### Database Migrations

Picframe uses a code-based migration system to handle schema changes for both `config.db3` and `media_cache.db3`.

To modify a database schema:
1.  Open the relevant repository file (`src/picframe/core/repositories/sqlite_config.py` or `sqlite_media.py`).
2.  Locate the `MIGRATIONS` list (e.g., `CONFIG_MIGRATIONS`).
3.  Append a new `Migration` object to the list.
4.  Increment the `version` integer sequentially.
5.  Provide the SQL `up_script` to execute the schema change.

Example:
```python
CONFIG_MIGRATIONS = [
    # ... existing migrations ...
    Migration(
        version=2,
        up_script="ALTER TABLE app_config ADD COLUMN description TEXT;"
    )
]
```
The `MigrationManager` will automatically detect and apply this script during the next application startup.
