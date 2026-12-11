"""WebKitGTK overlay renderer — IPC client for the out-of-process worker (#739).

This is the production :class:`IOverlayController` implementation. It mirrors
:class:`GstVideoRenderer`: the main process stays GTK/WebKit-free, and the
heavy browser engine runs in its own subprocess (``overlay_worker.py``)
spawned via :func:`subprocess.Popen`. Communication is newline-delimited JSON
over a Unix-domain socket.

The renderer is the event-bus bridge for the overlay:

* It forwards live config (``OverlayConfigChangedEvent``) to the worker.
* It drives opacity from video reveal render actions (``RenderCommand``):
  ``PROMOTE_VIDEO_REVEAL`` -> opacity 0 (video shows through), ``PARK``/``WAKE``
  -> opacity 1, so the overlay stays present + input-capturing, never withdrawn.
* It republishes worker input events (``InputEvent``) as ``CommandEvent``s so
  the playback engine reacts to touch/keyboard navigation from the overlay.

Graceful degradation: if WebKitGTK is not importable, :meth:`is_available`
returns ``False`` and :meth:`start` publishes a
``SystemErrorEvent(code="webkit_unavailable")`` instead of spawning the worker,
so picframe runs unchanged without the overlay.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from multiprocessing.connection import Client, Connection
from pathlib import Path
from typing import Any

from picframe.core.events.dto import (
    RENDER_PARK_VIDEO_REVEAL,
    RENDER_PROMOTE_VIDEO_REVEAL,
    RENDER_WAKE_VIDEO_REVEAL,
    Command,
    CommandEvent,
    CurrentMediaChangedEvent,
    DisplayPowerEvent,
    OverlayConfigChangedEvent,
    OverlayVisibilityChangedEvent,
    RenderCommand,
    RendererConfigUpdatedEvent,
    State,
    StateEvent,
    SystemErrorEvent,
)
from picframe.core.events.interfaces import IEventPublisher, IEventSubscriber
from picframe.core.exceptions import NetworkError
from picframe.core.models.media import DisplayItem, MediaItem
from picframe.core.models.network import NetworkStatus
from picframe.core.models.overlay import PluginDescriptor
from picframe.core.ports.hal import IDisplayPower, INetworkManager
from picframe.core.ports.overlay import IOverlayController
from picframe.core.renderers.overlay_ipc import (
    ADDRESS_DATA_KEY,
    ADDRESS_PLUGIN_ID,
    INPUT_ACTION_DISPLAY_OFF,
    INPUT_ACTION_NEXT,
    INPUT_ACTION_PREV,
    INPUT_ACTION_REBOOT_HOST,
    INPUT_ACTION_RESTART_SERVICE,
    INPUT_ACTION_ROTATE_DISPLAY,
    INPUT_ACTION_SHUTDOWN_HOST,
    INPUT_ACTION_STOP,
    INPUT_ACTION_TOGGLE,
    INPUT_ACTION_TRASH_CURRENT,
    MEDIA_TYPE_ACTIONS,
    NETWORK_REQUEST_CONNECT,
    NETWORK_REQUEST_SCAN,
    SETTINGS_REQUEST_CLEAR_PASSWORD,
    SETTINGS_REQUEST_SET,
    SETTINGS_REQUEST_SET_PASSWORD,
    SETTINGS_REQUEST_STATUS,
    BrightnessRequestEvent,
    BrightnessResultCommand,
    InputEvent,
    MediaChangedCommand,
    NetworkRequestEvent,
    NetworkResultCommand,
    OnScreenPluginsChangedEvent,
    OverlayErrorEvent,
    OverlayIpcMessage,
    PlaybackStateChangedCommand,
    PluginDataCommand,
    ReadyEvent,
    ReloadCommand,
    SetConfigCommand,
    SetOpacityCommand,
    SettingsRequestEvent,
    SettingsResultCommand,
    ShutdownCommand,
    VisiblePluginsChangedEvent,
    parse_overlay_ipc_message,
)
from picframe.core.services.frame_settings import (
    SETTING_MEDIA_TYPES,
    FrameSettings,
    FrameSettingsError,
)
from picframe.core.services.media_library import MediaLibraryError, MediaLibraryService
from picframe.core.utils.qr_code import qr_matrix
from picframe.infrastructure.os import egl_probe
from picframe.infrastructure.overlay.plugin_loader import PluginLoader

logger = logging.getLogger(__name__)

_WEBKIT_UNAVAILABLE_CODE = "webkit_unavailable"
_WORKER_SOCKET_TIMEOUT_SECONDS = float(
    os.environ.get("PICFRAME_OVERLAY_WORKER_SOCKET_TIMEOUT", "20")
)
_WORKER_SOCKET_POLL_SECONDS = 0.1
# How often the address panel's QR code is rebuilt at most: often enough to
# follow a Wi-Fi change, rarely enough that nmcli is not run on every photo.
_ADDRESS_REFRESH_SECONDS = 60.0

# Genuine playback states published by the engine's ``_change_state`` (#783).
# ``CONFIG_CHANGED`` (ConfigService) and ``STATS_UPDATED``/``SLEEPING`` (system
# services) are *signal* events, not the engine's playback state, so they are
# NOT forwarded to the dock — forwarding them would flip the Play/Pause icon
# (and risk a false pause-pin) on every config change while playback is still
# ``PLAYING``.
_PLAYBACK_STATES = frozenset(
    {
        State.IDLE,
        State.PLAYING,
        State.PAUSED,
        State.TRANSITIONING,
        State.PREPARING_VIDEO,
        State.ERROR,
    }
)

# Exif keys mirrored from ``api.app.MEDIA_DTO_EXIF_KEYS`` so the overlay's
# ``CurrentMedia.exif`` blob is identical to the ``/ws/state`` payload shape.
# The controller is a core module and must not import from the API layer, so the
# key set is duplicated here with a reference to the canonical source.
_OVERLAY_EXIF_KEYS = (
    "make",
    "model",
    "lens",
    "f_number",
    "exposure_time",
    "iso",
    "focal_length",
    "exif_datetime",
    "caption",
    "tags",
    "location",
    "title",
    "rating",
    "width",
    "height",
    "orientation",
    "duration",
    "codec",
    "pixel_format",
    "framerate",
    "bitrate",
    "displayed_count",
    "last_displayed",
)


def _media_item_to_overlay_dict(item: MediaItem) -> dict[str, Any]:
    """Build a ``CurrentMedia``-shaped dict from a core ``MediaItem``.

    Mirrors ``api.app._media_item_to_dto`` but works from the core model
    directly, without a ``MediaRepository``: the indexer already resolved
    ``MediaItem.location`` to a name string at scan time, so ``location_name``
    is derived from that field without a live reverse-geocode lookup. The result
    is the same ``{file_path, media_type, exif, location}`` shape the
    ``/ws/state`` WebSocket produces, so plugins consume both paths
    identically (#757).
    """
    data: dict[str, Any] = item.to_dict()
    file_path = str(data.get("filepath") or "no_pictures.jpg")
    location: dict[str, float] | None = None
    if data.get("latitude") is not None and data.get("longitude") is not None:
        location = {"lat": float(data["latitude"]), "lon": float(data["longitude"])}
    exif: dict[str, Any] = {}
    for key in _OVERLAY_EXIF_KEYS:
        if key in data and data[key] is not None:
            if key == "location" and isinstance(data[key], dict):
                continue
            exif[key] = data[key]
    # ``MediaItem.location`` is the resolved location-name string; expose it as
    # ``location_name`` in exif (same as the WS DTO path).
    loc = data.get("location")
    if isinstance(loc, str) and loc:
        exif["location_name"] = loc
    elif "location" in exif and isinstance(exif["location"], str):
        exif["location_name"] = exif["location"]
    return {
        "file_path": file_path,
        "media_type": "video" if str(data.get("media_type", "")).lower() == "video" else "image",
        "exif": exif,
        "location": location,
    }


def _display_item_media_ids(media_item: Any) -> tuple[int, ...]:
    """The library ids of everything a ``CurrentMediaChangedEvent`` puts on screen."""
    if isinstance(media_item, DisplayItem):
        items = list(media_item.items)
    elif isinstance(media_item, MediaItem):
        items = [media_item]
    else:
        return ()
    return tuple(item.id for item in items if isinstance(item.id, int))


def _display_item_to_overlay_dict(media_item: Any) -> dict[str, Any]:
    """Extract the primary ``MediaItem`` from a ``CurrentMediaChangedEvent`` payload.

    The event carries a :class:`DisplayItem` (one slideshow slot, possibly a
    portrait pair). The overlay only needs the primary item's metadata, so we
    resolve via the ``primary`` property and map it. Falls back to an empty
    placeholder dict for unexpected payload shapes so a malformed event never
    crashes the listener.
    """
    if isinstance(media_item, DisplayItem):
        return _media_item_to_overlay_dict(media_item.primary)
    if isinstance(media_item, MediaItem):
        return _media_item_to_overlay_dict(media_item)
    return {"file_path": "no_pictures.jpg", "media_type": "image", "exif": {}, "location": None}


# Probe priority for the WebKitGTK typelib. ``WebKit`` 6.x targets GTK4; the
# 4.1 series targets GTK3 but is still common on Raspberry Pi OS. We accept
# whichever imports first.
_WEBKIT_PROBE_VERSIONS = (("WebKit", "6.0"), ("WebKit2", "4.1"))

# The gtk4-layer-shell runtime .so must be loaded *before* libwayland-client or
# ``Gtk4LayerShell.init_for_window()`` returns without raising but never
# actually creates a layer surface (the window then renders invisibly behind
# pi3d). The official workaround is ``LD_PRELOAD`` (see gtk4-layer-shell's
# linking.md). We resolve the .so once at spawn time.
_LAYER_SHELL_SONAME = "libgtk4-layer-shell.so.0"
_LAYER_SHELL_SEARCH_DIRS = (
    "/usr/lib/aarch64-linux-gnu",
    "/usr/lib/arm-linux-gnueabihf",
    "/usr/lib/x86_64-linux-gnu",
    "/usr/lib",
    "/usr/local/lib",
)


# Private copy of an older Mesa (Debian's, with OpenGL ES 1) that the installer
# puts here on systems whose Mesa breaks GTK's EGL config choice. Only the
# overlay worker loads it. See picframe.infrastructure.os.egl_probe.
PRIVATE_MESA_DIR = "/usr/local/lib/picframe-mesa"
_PRIVATE_MESA_EGL = "libEGL_mesa.so.0"
_EGL_PROBE_TIMEOUT_SECONDS = 10.0


def _private_mesa_installed(mesa_dir: str = PRIVATE_MESA_DIR) -> bool:
    """Return ``True`` when the installer's private Mesa copy is present."""
    return os.path.isfile(os.path.join(mesa_dir, _PRIVATE_MESA_EGL))


def _system_egl_has_gtk_configs() -> bool | None:
    """Run the EGL check in a child process against the system Mesa.

    Returns:
        bool | None: ``True`` when GTK can get an EGL config, ``False`` when it
        cannot (the Mesa regression), ``None`` when the check could not run.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-m", "picframe.infrastructure.os.egl_probe"],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=_EGL_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Could not run the EGL check for the overlay: %s", e)
        return None
    if result.returncode == egl_probe.EXIT_CONFIGS_FOUND:
        return True
    if result.returncode == egl_probe.EXIT_NO_CONFIGS:
        return False
    logger.warning(
        "EGL check for the overlay was inconclusive (exit code %s): %s",
        result.returncode,
        (result.stderr or "").strip(),
    )
    return None


def _resolve_layer_shell_so() -> str | None:
    """Return the absolute path to the gtk4-layer-shell runtime ``.so``.

    Prefers the path reported by ``ldconfig -p`` (the canonical resolution), and
    falls back to globbing the common multiarch library directories. Returns
    ``None`` when the library is not installed, which keeps the worker env a
    no-op on dev boxes / OSes without the package (the plain-window graceful
    degrade still applies).
    """
    try:
        result = subprocess.run(
            ["ldconfig", "-p"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5.0,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        for line in result.stdout.splitlines():
            # ldconfig lines look like: "\tlibgtk4-layer-shell.so.0 (libc6,AArch64) => /path"
            if _LAYER_SHELL_SONAME in line and "=>" in line:
                path = line.rsplit("=>", 1)[1].strip()
                if path and os.path.exists(path):
                    return path
    for directory in _LAYER_SHELL_SEARCH_DIRS:
        candidate = os.path.join(directory, _LAYER_SHELL_SONAME)
        if os.path.exists(candidate):
            try:
                return os.path.realpath(candidate)
            except OSError:
                return candidate
    return None


def _layer_shell_typelib_present() -> bool:
    """Return ``True`` when the gtk4-layer-shell *typelib* is importable.

    GObject-introspection loads the backing ``.so`` lazily on first call, not
    at import, so this can be ``True`` while the runtime
    ``libgtk4-layer-shell.so.0`` is absent — the exact mismatch that makes the
    overlay render invisibly behind pi3d. Safe to call from the main process
    (it does not dlopen the ``.so``), mirroring :func:`_probe_webkit`.
    """
    try:
        import gi

        gi.require_version("Gtk4LayerShell", "1.0")
        return True
    except (ImportError, ValueError):
        return False


class WebKitOverlayRenderer(IOverlayController):
    """Out-of-process WebKitGTK overlay controller (IPC client)."""

    def __init__(
        self,
        event_publisher: IEventPublisher,
        event_subscriber: IEventSubscriber,
        plugin_loader: PluginLoader,
        html_dir: str,
        plugin_dir: str,
        ws_port: int = 9000,
        overlay_config: dict[str, Any] | None = None,
        time_fade: float = 2.0,
        network_manager: INetworkManager | None = None,
        frame_settings: FrameSettings | None = None,
        display_rotation_state: Callable[[], dict[str, Any]] | None = None,
        display_power: IDisplayPower | None = None,
        media_library: MediaLibraryService | None = None,
    ) -> None:
        self._publisher = event_publisher
        self._subscriber = event_subscriber
        self._plugin_loader = plugin_loader
        self._html_dir = html_dir
        self._plugin_dir = plugin_dir
        self._ws_port = ws_port
        self._overlay_config = overlay_config or {}
        # Image blend time (``model.fade_time`` / ``RendererConfig.time_fade``),
        # injected into the shell config so the ``media_change`` wake-after-blend
        # driver (#757) waits for the new photo to finish crossfading before
        # revealing the auto-shown text panel. Kept live via
        # ``RendererConfigUpdatedEvent`` so Appearance edits take effect without
        # a restart.
        self._time_fade = float(time_fade)
        # Answers status/scan/connect requests from the built-in Wi-Fi plugin.
        # ``None`` when the host has no network manager; requests then fail
        # with a readable error instead of hanging the plugin.
        self._network_manager = network_manager
        # Answers requests from the built-in Settings plugin. ``None`` when the
        # renderer was built without it; requests then fail with a readable
        # error.
        self._frame_settings = frame_settings
        # Describes the dock's orientation button (shown when the output can be
        # rotated); see ``DisplayRotationService.dock_state``.
        self._display_rotation_state = display_rotation_state
        # The ``model.media_types`` value last sent to the shell, so a model
        # config change re-sends the config only when the dock's media button
        # has something new to show.
        self._last_media_types: str | None = None
        # The config most recently built for the worker. A push identical to
        # it is skipped: every push re-mounts the open panels, which would
        # throw away unsaved edits in the Settings panel.
        self._last_worker_config: dict[str, Any] | None = None
        # Reads the brightness for the dock's slider (setting it goes through
        # ``Command.SET_BRIGHTNESS`` like the Remote page).
        self._display_power = display_power
        # Moves what is on screen to the recycle bin for the dock's remove
        # button; the same service the Media page uses, so the bin stays one.
        self._media_library = media_library
        # Media ids on screen now (two for a portrait pair), for that button.
        self._on_screen_media_ids: tuple[int, ...] = ()
        self._on_screen_lock_ids = threading.Lock()
        # The address panel's last pushed value and when it was rebuilt.
        self._address_lock = threading.Lock()
        self._last_address: dict[str, Any] | None = None
        self._address_checked_at = 0.0

        self._socket_path = f"/tmp/picframe_overlay_{os.getpid()}.sock"
        self._worker_process: subprocess.Popen[str] | None = None
        self._conn: Connection | None = None
        self._running = False
        self._listener_thread: threading.Thread | None = None
        self._subscribed = False
        self._stopped = False  # set by public stop() (shutdown); NOT by worker crash
        self._availability: bool | None = None
        # Guard for the display power-on restart path so a rapid sequence of
        # ``DisplayPowerEvent``s cannot overlap a stop/start cycle, and so the
        # restart is skipped during shutdown. ``threading.Lock`` serializes the
        # check-and-set of ``_restarting``; ``_restarting`` prevents re-entrancy.
        self._restart_lock = threading.Lock()
        self._restarting = False
        # Last on-screen (runtime) plugin set reported by the worker (#766).
        # Cached so a fresh browser connect (``CommandEvent(REQUEST_STATE)``)
        # can replay the current on-screen visibility — otherwise the Remote
        # tab falls back to the persisted ``visible_plugins`` set and its tile
        # highlights stay lit while the dock icon correctly de-activates during
        # auto-hide. ``None`` = no on-screen event seen yet this run.
        self._last_on_screen_plugins: tuple[str, ...] | None = None
        self._on_screen_lock = threading.Lock()
        # Last playback state forwarded to the worker (#783). Cached so a fresh
        # browser connect (``CommandEvent(REQUEST_STATE)``) replays the dock's
        # Play/Pause icon + pause-pin state — otherwise the dock would reset to
        # its default (playing) until the next state change. ``None`` = no state
        # event seen yet this run.
        self._last_playback_state: str | None = None
        # Whether the worker should load the installer's private Mesa: decided
        # once per renderer by :meth:`_private_mesa_dir`, and dropped for good
        # if a worker started with it fails to come up.
        self._private_mesa_decided = False
        self._private_mesa: str | None = None

    # --- IOverlayController ---

    def list_plugins(self) -> list[PluginDescriptor]:
        """Return discovered plugin descriptors (delegated to the loader)."""
        return self._plugin_loader.list_plugins()

    def is_available(self) -> bool:
        """Return ``True`` when the WebKitGTK backend is importable."""
        if self._availability is None:
            self._availability = _probe_webkit()
        return self._availability

    def start(self) -> None:
        """Start the overlay worker subprocess and subscribe to events."""
        self._stopped = False
        if self._running:
            return
        if not self.is_available():
            logger.warning("WebKitGTK is not available; overlay disabled.")
            self._publisher.publish(
                SystemErrorEvent(
                    message="WebKitGTK is not installed; touch overlay is unavailable.",
                    component="WebKitOverlayRenderer",
                    code=_WEBKIT_UNAVAILABLE_CODE,
                )
            )
            return
        self._start_worker()
        if not self._running:
            return
        self._subscribe_events()
        # Apply the initial config so the shell boots with the right
        # enabled/visible set + display mode + plugin config.
        self._send_command(SetConfigCommand(config=self._worker_config()))

    def _worker_config(self) -> dict[str, Any]:
        """Return the overlay config dict augmented with the live ``time_fade``
        and the dock orientation button state (``display_rotation``).

        The shell reads ``time_fade`` to delay the ``media_change`` auto-wake
        until the image blend has finished (#757). The worker's
        ``_build_shell_config`` passes extra keys through unchanged, and the
        shell's ``OverlayShellConfig`` type treats it as optional.
        """
        config = dict(self._overlay_config)
        config["time_fade"] = self._time_fade
        if self._display_rotation_state is not None:
            config["display_rotation"] = self._display_rotation_state()
        media_types = self._current_media_types()
        if media_types is not None:
            # The dock's media button shows this choice; it is hidden when
            # the key is missing.
            config["media_types"] = media_types
        self._last_media_types = media_types
        self._last_worker_config = config
        return config

    def _current_media_types(self) -> str | None:
        """Return the live ``model.media_types`` choice, or ``None`` without settings."""
        if self._frame_settings is None:
            return None
        try:
            return self._frame_settings.media_types()
        except Exception as exc:
            logger.warning("WebKitOverlayRenderer: could not read media_types: %s", exc)
            return None

    def stop(self) -> None:
        """Stop the worker subprocess and unsubscribe from events."""
        self._stopped = True
        self._unsubscribe_events()
        self._cleanup()

    def set_opacity(self, opacity: float) -> None:
        """Set the overlay surface opacity (0.0 = transparent, 1.0 = opaque)."""
        self._send_command(SetOpacityCommand(opacity=float(opacity)))

    def reload(self) -> None:
        """Reload the overlay shell / re-scan plugins after a change."""
        self._send_command(ReloadCommand())

    # --- Worker lifecycle ---

    def _start_worker(self) -> None:
        """Spawn the overlay worker subprocess and establish the IPC socket.

        When the worker is started with the private Mesa and does not come up,
        it is retried once with the system Mesa, and the private copy is not
        used again by this renderer.
        """
        mesa_dir = self._private_mesa_dir()
        try:
            try:
                self._spawn_worker(self._worker_environment(mesa_dir))
            except Exception as e:
                if mesa_dir is None:
                    raise
                logger.warning(
                    "Overlay worker did not start with the private Mesa in %s (%s); "
                    "retrying with the system Mesa.",
                    mesa_dir,
                    e,
                )
                self._private_mesa = None
                self._cleanup()
                self._spawn_worker(self._worker_environment(None))
        except Exception as e:
            logger.error("Failed to start overlay worker: %s", e)
            self._publisher.publish(
                SystemErrorEvent(
                    message=f"Failed to start overlay worker: {e}",
                    component="WebKitOverlayRenderer",
                    code=_WEBKIT_UNAVAILABLE_CODE,
                )
            )
            self._cleanup()

    def _private_mesa_dir(self) -> str | None:
        """Return the private Mesa directory when the overlay worker needs it.

        It is used only when the installer put it in place and the system
        Mesa gives GTK no EGL config, so the workaround switches itself off
        once a fixed Mesa or GTK is installed. Decided once per renderer.
        """
        if self._private_mesa_decided:
            return self._private_mesa
        self._private_mesa_decided = True
        if not _private_mesa_installed():
            return None
        has_configs = _system_egl_has_gtk_configs()
        if has_configs is False:
            logger.info(
                "System Mesa gives GTK no EGL config; the overlay uses the private Mesa in %s.",
                PRIVATE_MESA_DIR,
            )
            self._private_mesa = PRIVATE_MESA_DIR
        elif has_configs is True:
            logger.info(
                "System Mesa works with GTK; the private Mesa in %s is not needed.",
                PRIVATE_MESA_DIR,
            )
        return self._private_mesa

    def _spawn_worker(self, env: dict[str, str]) -> None:
        """Start the worker with ``env`` and connect to it, or raise."""
        worker_script = (
            Path(__file__).parent.parent.parent / "infrastructure" / "overlay" / "overlay_worker.py"
        )
        self._worker_process = subprocess.Popen(
            [
                sys.executable,
                str(worker_script),
                "--socket",
                self._socket_path,
                "--html-dir",
                str(self._html_dir),
                "--plugin-dir",
                str(self._plugin_dir),
                "--ws-port",
                str(self._ws_port),
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self._start_worker_log_reader()

        assert self._worker_process is not None
        deadline = time.monotonic() + _WORKER_SOCKET_TIMEOUT_SECONDS
        while time.monotonic() < deadline and not os.path.exists(self._socket_path):
            return_code = self._worker_process.poll()
            if return_code is not None:
                raise RuntimeError(
                    f"Overlay worker exited before creating IPC socket "
                    f"(exit code {return_code}).{self._worker_log_summary()}"
                )
            time.sleep(_WORKER_SOCKET_POLL_SECONDS)

        if not os.path.exists(self._socket_path):
            raise RuntimeError(
                f"Overlay worker failed to create IPC socket within "
                f"{_WORKER_SOCKET_TIMEOUT_SECONDS:.0f} seconds."
                f"{self._worker_log_summary()}"
            )

        self._conn = Client(self._socket_path, family="AF_UNIX")
        self._running = True
        self._listener_thread = threading.Thread(target=self._listen_for_events, daemon=True)
        self._listener_thread.start()
        logger.info("Successfully connected to overlay worker subprocess.")

    def _worker_environment(self, mesa_dir: str | None = None) -> dict[str, str]:
        """Return the environment for the overlay worker process.

        Enforce ``GDK_BACKEND=wayland`` so GTK4/WebKitGTK always uses native
        Wayland (X11 is not a supported target - see .clinerules). When the
        gtk4-layer-shell runtime ``.so`` is installed, preload it so the library
        links before ``libwayland-client``; otherwise
        ``Gtk4LayerShell.init_for_window()`` silently fails to create a layer
        surface (the window renders invisibly behind pi3d). See
        gtk4-layer-shell's linking.md for the rationale.

        GTK's Vulkan renderer is turned off (``GDK_DISABLE=vulkan``) because on
        the Raspberry Pi it makes the transparent overlay flicker; GTK then uses
        OpenGL. A value already in the environment is kept.

        Args:
            mesa_dir: The private Mesa directory to load instead of the system
                Mesa (see :meth:`_private_mesa_dir`), or ``None``.
        """
        env = os.environ.copy()
        env["GDK_BACKEND"] = "wayland"
        env.setdefault("GDK_DISABLE", "vulkan")
        if mesa_dir is not None:
            existing = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{mesa_dir}:{existing}" if existing else mesa_dir
            # libgbm looks for its backend in the system Mesa unless told
            # otherwise, and mixing the two Mesa versions crashes WebKit.
            env["GBM_BACKENDS_PATH"] = os.path.join(mesa_dir, "gbm")
        layer_shell_so = _resolve_layer_shell_so()
        if layer_shell_so:
            existing = env.get("LD_PRELOAD", "")
            env["LD_PRELOAD"] = f"{layer_shell_so}:{existing}" if existing else layer_shell_so
            logger.info("Preloading gtk4-layer-shell for overlay worker: %s", layer_shell_so)
        elif _layer_shell_typelib_present():
            # The typelib is installed but its backing runtime .so is missing:
            # ``init_for_window`` will fail to dlopen it and the layer surface
            # never renders on top of pi3d, so the clock stays invisible. This
            # is the common "no clock, photos fine" failure mode — surface it at
            # the default (WARNING) log level instead of only as a worker-side
            # GTK warning buried in INFO-piped output.
            logger.warning(
                "gtk4-layer-shell typelib is installed but the runtime "
                "libgtk4-layer-shell.so.0 could not be resolved; the overlay "
                "surface will render behind pi3d and be invisible. Install the "
                "runtime package, e.g.: sudo apt install libgtk4-layer-shell0"
            )
        return env

    def _start_worker_log_reader(self) -> None:
        if self._worker_process is None or self._worker_process.stdout is None:
            return
        thread = threading.Thread(
            target=self._log_worker_output, args=(self._worker_process.stdout,), daemon=True
        )
        thread.start()

    def _log_worker_output(self, stream: Any) -> None:
        for raw_line in stream:
            line = str(raw_line).rstrip()
            if line:
                logger.info("Overlay worker: %s", line)

    def _worker_log_summary(self) -> str:
        return ""

    def _listen_for_events(self) -> None:
        """Background thread: listen for events from the worker."""
        while self._running and self._conn:
            try:
                if self._conn.poll(1.0):
                    msg_json = self._conn.recv()
                    msg = parse_overlay_ipc_message(msg_json)
                    if msg:
                        self._handle_event(msg)
            except EOFError:
                logger.warning("Overlay IPC connection closed by worker.")
                self._running = False
                break
            except Exception as e:
                logger.error("Error reading overlay IPC event: %s", e)

    def _handle_event(self, event: OverlayIpcMessage) -> None:
        """Translate worker IPC events into domain events."""
        if isinstance(event, ReadyEvent):
            logger.info("Overlay worker reported ready.")
            self._refresh_address(force=True)
        elif isinstance(event, BrightnessRequestEvent):
            self._start_brightness_request(event.value)
        elif isinstance(event, InputEvent):
            if event.action == INPUT_ACTION_TRASH_CURRENT:
                self._start_trash_current()
                return
            media_types = MEDIA_TYPE_ACTIONS.get(event.action)
            if media_types is not None:
                self._start_media_types_change(media_types)
                return
            command = _command_for_input_action(event.action)
            if command is not None:
                self._publisher.publish(CommandEvent(command=command))
        elif isinstance(event, OverlayErrorEvent):
            logger.error("Overlay worker error: %s", event.details)
            self._publisher.publish(
                SystemErrorEvent(
                    message=event.details,
                    component="WebKitOverlayRenderer",
                    code=event.code,
                )
            )
        elif isinstance(event, VisiblePluginsChangedEvent):
            # The dock toggle changed the expanded plugin set (#765). Republish
            # it as the exact ``CommandEvent(SET_CONFIG, {overlay:
            # {visible_plugins}})`` the Remote/Appearance REST endpoint
            # (``PUT /api/workflow-config``) publishes. ConfigService then
            # persists it to ``config.db3`` and emits
            # ``OverlayConfigChangedEvent``, which this renderer forwards back
            # to the worker/shell — so the dock's optimistic update is
            # reconciled with the persisted truth and both UIs stay in sync.
            self._publisher.publish(
                CommandEvent(
                    command=Command.SET_CONFIG,
                    payload={"overlay": {"visible_plugins": list(event.visible_plugins)}},
                )
            )
        elif isinstance(event, NetworkRequestEvent):
            self._start_network_request(event)
        elif isinstance(event, SettingsRequestEvent):
            self._start_settings_request(event)
        elif isinstance(event, OnScreenPluginsChangedEvent):
            # The on-screen (runtime) visibility of expanded plugins changed
            # (#766) — an auto-hide fade, wake, media_change re-arm, or toggle.
            # This is **not** persisted to ``config.db3`` (auto-hide is a
            # client-side CSS fade), so it does NOT go through
            # ``CommandEvent(SET_CONFIG)``. Republish it directly as the
            # ``OverlayVisibilityChangedEvent`` domain event the ``/ws/state``
            # endpoint forwards to browsers, so the Remote tile highlights
            # mirror the on-screen state instead of the persisted
            # ``visible_plugins`` set. Cache the set so a fresh browser connect
            # (``CommandEvent(REQUEST_STATE)``) can replay the current on-screen
            # state instead of falling back to ``visible_plugins`` (assume shown)
            # while a panel is auto-hidden.
            with self._on_screen_lock:
                self._last_on_screen_plugins = event.on_screen_plugins
            self._publisher.publish(
                OverlayVisibilityChangedEvent(on_screen_plugins=event.on_screen_plugins)
            )

    def _start_brightness_request(self, value: float | None) -> None:
        """Set the brightness, or read it for the dock's slider (off this thread)."""
        if value is not None:
            self._publisher.publish(
                CommandEvent(command=Command.SET_BRIGHTNESS, payload=max(0.0, min(1.0, value)))
            )
            return
        threading.Thread(
            target=self._answer_brightness,
            name="OverlayBrightness",
            daemon=True,
        ).start()

    def _answer_brightness(self) -> None:
        level: float | None = None
        if self._display_power is not None:
            try:
                level = self._display_power.get_brightness()
            except Exception as exc:
                logger.warning(f"WebKitOverlayRenderer: Could not read the brightness: {exc}")
        self._send_command(BrightnessResultCommand(value=level))

    def _start_trash_current(self) -> None:
        """Move what is on screen to the recycle bin, off the IPC thread."""
        with self._on_screen_lock_ids:
            media_ids = self._on_screen_media_ids
        if self._media_library is None or not media_ids:
            logger.warning(
                "WebKitOverlayRenderer: dock asked to remove the current item, but %s.",
                "the recycle bin is not available" if media_ids else "nothing is on screen",
            )
            return
        threading.Thread(
            target=self._trash_current,
            args=(media_ids,),
            name="OverlayTrashCurrent",
            daemon=True,
        ).start()

    def _trash_current(self, media_ids: tuple[int, ...]) -> None:
        if self._media_library is None:
            return
        try:
            result = self._media_library.trash(media_ids)
        except MediaLibraryError as exc:
            message = f"Could not move this to the recycle bin: {exc}"
            logger.error(f"WebKitOverlayRenderer: {message}")
            self._publisher.publish(
                SystemErrorEvent(message=message, component="WebKitOverlayRenderer")
            )
            return
        for failure in result.get("failed", []):
            logger.warning(
                "WebKitOverlayRenderer: media %s was not moved to the recycle bin (%s).",
                failure.get("id"),
                failure.get("reason"),
            )
        if result.get("trashed"):
            logger.info(
                "WebKitOverlayRenderer: moved media %s to the recycle bin from the dock.",
                result["trashed"],
            )
            self._publisher.publish(CommandEvent(command=Command.NEXT))

    def _refresh_address(self, force: bool = False) -> None:
        """Rebuild the address panel's QR code off this thread, at most once a minute."""
        if self._network_manager is None:
            return
        now = time.monotonic()
        with self._address_lock:
            if not force and now - self._address_checked_at < _ADDRESS_REFRESH_SECONDS:
                return
            self._address_checked_at = now
        threading.Thread(
            target=self._push_address,
            name="OverlayAddress",
            daemon=True,
        ).start()

    def _push_address(self) -> None:
        address = self._address_info()
        with self._address_lock:
            if address == self._last_address:
                return
            self._last_address = address
        self._send_command(
            PluginDataCommand(plugin_id=ADDRESS_PLUGIN_ID, key=ADDRESS_DATA_KEY, value=address)
        )

    def _address_info(self) -> dict[str, Any]:
        """The frame's web address and its QR code, for the address panel."""
        info: dict[str, Any] = {"url": None, "qr": None, "hostname": None}
        status = self._read_network_status()
        url = self._frame_url(status, "/") if status is not None else None
        if status is None or url is None:
            return info
        info["url"] = url
        info["hostname"] = status.hostname
        info["qr"] = self._qr_rows(url, "address")
        return info

    def _read_network_status(self) -> NetworkStatus | None:
        """Return the network status, or None without a network manager or on error."""
        if self._network_manager is None:
            return None
        try:
            return self._network_manager.status()
        except Exception as exc:
            logger.warning(f"WebKitOverlayRenderer: Could not read the network status: {exc}")
            return None

    def _frame_url(self, status: NetworkStatus, path: str) -> str | None:
        """
        Return ``http://<ip>[:port]<path>`` for the frame, or None while offline.

        The IP address is used rather than the .local name because every
        phone can open it, including older Android versions without mDNS.
        """
        if not status.connected or not status.ip_address:
            return None
        port = "" if self._ws_port == 80 else f":{self._ws_port}"
        return f"http://{status.ip_address}{port}{path}"

    @staticmethod
    def _qr_rows(url: str, what: str) -> list[str] | None:
        """Return the QR code rows ("1" dark, "0" light) for url, or None on error."""
        try:
            return qr_matrix(url)
        except Exception as exc:
            logger.warning(f"WebKitOverlayRenderer: Could not build the {what} QR code: {exc}")
            return None

    def _start_network_request(self, event: NetworkRequestEvent) -> None:
        """Answer a Wi-Fi plugin request on a short-lived thread.

        A connect can take up to a minute, so it must not block the IPC
        listener thread.
        """
        threading.Thread(
            target=lambda: self._send_command(self._handle_network_request(event)),
            name="OverlayNetworkRequest",
            daemon=True,
        ).start()

    def _handle_network_request(self, event: NetworkRequestEvent) -> NetworkResultCommand:
        """Run a Wi-Fi plugin request against the network manager.

        ``connect`` answers with the status after connecting so the plugin can
        show the new connection without a second request. Status answers also
        carry ``web_port`` so the plugin can show the web interface address, and
        ``upload_qr``, a QR code for the upload page, when connected.
        """
        if self._network_manager is None:
            return NetworkResultCommand(
                request_id=event.request_id,
                request=event.request,
                ok=False,
                error="Network management is not available on this host.",
            )
        if event.request == NETWORK_REQUEST_CONNECT and (
            not 1 <= len(event.ssid) <= 32 or len(event.password) > 63
        ):
            return NetworkResultCommand(
                request_id=event.request_id,
                request=event.request,
                ok=False,
                error="The network name or password is too long or empty.",
            )
        try:
            data: Any
            if event.request == NETWORK_REQUEST_SCAN:
                data = [asdict(network) for network in self._network_manager.scan_wifi()]
            else:
                if event.request == NETWORK_REQUEST_CONNECT:
                    logger.info(f"WebKitOverlayRenderer: connecting to Wi-Fi '{event.ssid}'")
                    self._network_manager.connect_wifi(event.ssid, event.password or None)
                status = self._network_manager.status()
                data = {
                    **asdict(status),
                    "web_port": self._ws_port,
                    "upload_qr": self._upload_qr(status),
                }
        except NetworkError as exc:
            logger.warning(f"WebKitOverlayRenderer: network {event.request} failed: {exc}")
            return NetworkResultCommand(
                request_id=event.request_id, request=event.request, ok=False, error=str(exc)
            )
        except Exception as exc:
            # Always answer, or the panel waits out its full request timeout.
            logger.error(
                f"WebKitOverlayRenderer: network {event.request} failed unexpectedly: {exc}",
                exc_info=True,
            )
            return NetworkResultCommand(
                request_id=event.request_id,
                request=event.request,
                ok=False,
                error="The frame could not complete the request.",
            )
        return NetworkResultCommand(
            request_id=event.request_id, request=event.request, ok=True, data=data
        )

    def _start_settings_request(self, event: SettingsRequestEvent) -> None:
        """Answer a Settings plugin request on a short-lived thread.

        Each answer reads the network status for the upload address, which
        runs ``nmcli``, so it must not block the IPC listener thread.
        """
        threading.Thread(
            target=lambda: self._send_command(self._handle_settings_request(event)),
            name="OverlaySettingsRequest",
            daemon=True,
        ).start()

    def _start_media_types_change(self, media_types: str) -> None:
        """Store a dock media button choice off the IPC listener thread."""
        if self._frame_settings is None:
            logger.warning(
                "WebKitOverlayRenderer: dock asked to show %s, but settings are not available.",
                media_types,
            )
            return
        threading.Thread(
            target=self._apply_media_types,
            args=(media_types,),
            name="OverlayMediaTypes",
            daemon=True,
        ).start()

    def _apply_media_types(self, media_types: str) -> None:
        """Store ``model.media_types`` the same way the Settings panel does.

        FrameSettings writes the key and publishes ``SET_CONFIG``; the
        resulting ``CONFIG_CHANGED`` rebuilds the playlist and comes back
        through :meth:`_on_state_event` to confirm the dock's icon.
        """
        if self._frame_settings is None:
            return
        try:
            self._frame_settings.set_value(SETTING_MEDIA_TYPES, media_types)
        except Exception as exc:
            logger.error(
                "WebKitOverlayRenderer: could not show %s: %s", media_types, exc, exc_info=True
            )

    def _handle_settings_request(self, event: SettingsRequestEvent) -> SettingsResultCommand:
        """Run a Settings plugin request against :class:`FrameSettings`.

        Every answer carries the full settings snapshot (never the password)
        plus ``upload``: the frame's addresses, web port and upload QR code.
        """
        if self._frame_settings is None:
            return SettingsResultCommand(
                request_id=event.request_id,
                request=event.request,
                ok=False,
                error="Settings are not available on this frame.",
            )
        try:
            if event.request == SETTINGS_REQUEST_SET:
                snapshot = self._frame_settings.set_value(event.setting, event.value)
            elif event.request == SETTINGS_REQUEST_SET_PASSWORD:
                snapshot = self._frame_settings.set_password(event.password)
            elif event.request == SETTINGS_REQUEST_CLEAR_PASSWORD:
                snapshot = self._frame_settings.clear_password()
            elif event.request == SETTINGS_REQUEST_STATUS:
                snapshot = self._frame_settings.snapshot()
            else:
                raise FrameSettingsError(f"Unknown request: {event.request!r}")
        except FrameSettingsError as exc:
            logger.warning(f"WebKitOverlayRenderer: settings {event.request} refused: {exc}")
            return SettingsResultCommand(
                request_id=event.request_id, request=event.request, ok=False, error=str(exc)
            )
        except Exception as exc:
            # Always answer, or the panel waits out its full request timeout.
            logger.error(
                f"WebKitOverlayRenderer: settings {event.request} failed unexpectedly: {exc}",
                exc_info=True,
            )
            return SettingsResultCommand(
                request_id=event.request_id,
                request=event.request,
                ok=False,
                error="The frame could not change the setting.",
            )
        return SettingsResultCommand(
            request_id=event.request_id,
            request=event.request,
            ok=True,
            data={**snapshot, "upload": self._upload_info()},
        )

    def _upload_info(self) -> dict[str, Any]:
        """Return where the upload page can be reached, for the Settings panel."""
        info: dict[str, Any] = {
            "hostname": None,
            "ip_address": None,
            "web_port": self._ws_port,
            "upload_qr": None,
        }
        status = self._read_network_status()
        if status is not None and status.connected:
            info["hostname"] = status.hostname
            info["ip_address"] = status.ip_address
            info["upload_qr"] = self._upload_qr(status)
        return info

    def _upload_qr(self, status: NetworkStatus) -> list[str] | None:
        """
        Build a QR code for the upload page, for the Wi-Fi and Settings panels.

        Returns:
            list[str] | None: QR code rows ("1" dark, "0" light), or None when
                              disconnected or the code cannot be built.
        """
        url = self._frame_url(status, "/upload")
        return self._qr_rows(url, "upload") if url is not None else None

    def _send_command(self, cmd: OverlayIpcMessage) -> None:
        """Send a command to the worker."""
        if self._conn:
            try:
                self._conn.send(cmd.to_json())
            except Exception as e:
                logger.error("Failed to send overlay IPC command: %s", e)
        elif self._running:
            # A command arrived while running but the IPC connection was lost
            # (e.g. worker crashed). Without this line every media_changed /
            # config command is silently dropped, hiding a dead overlay.
            logger.warning(
                "Overlay IPC send dropped (no connection): type=%s",
                getattr(cmd, "type", type(cmd).__name__),
            )

    def _on_command_event(self, event: CommandEvent) -> None:
        """Replay the cached on-screen overlay visibility on a state request.

        A fresh browser connect publishes ``CommandEvent(REQUEST_STATE)`` so
        the playback engine republishes its state/media. The overlay's
        on-screen visibility has no "engine" to republish it, so this handler
        replays the last on-screen set cached from the worker
        (``OnScreenPluginsChangedEvent``). Without this the Remote tab's
        ``onScreenPlugins`` stays ``null`` and its tile highlights fall back to
        the persisted ``visible_plugins`` set (assume shown) while the dock
        icon correctly de-activates during auto-hide (#766). Republishing to all
        subscribers is idempotent for already-connected browsers (they re-apply
        the same set).
        """
        if event.command != Command.REQUEST_STATE:
            return
        with self._on_screen_lock:
            cached = self._last_on_screen_plugins
        if cached is not None:
            self._publisher.publish(OverlayVisibilityChangedEvent(on_screen_plugins=cached))
        # Replay the cached playback state so a freshly-(re)connected overlay
        # worker picks up the current Play/Pause icon + pause-pin state
        # instead of resetting to the default (playing) until the next state
        # change (#783). Idempotent for an already-current worker.
        cached_state = self._last_playback_state
        if cached_state is not None:
            self._send_command(PlaybackStateChangedCommand(state=cached_state))

    def _on_state_event(self, event: StateEvent) -> None:
        """Forward playback state to the worker so the dock stays in sync (#783).

        The controller publishes ``StateEvent`` on every playback state change
        (playing / paused / transitioning / ...). The overlay shell cannot rely
        on the cross-origin ``/ws/state`` WebSocket from its ``file://``
        surface, so the renderer forwards the same state name over the IPC
        bridge — the reliable path already used for media changes. The shell
        uses it to drive the two-state Play/Pause dock icon and pin the dock
        visible while paused. Caching it lets a worker respawn / browser
        reconnect replay the current state (see ``_on_command_event``).

        Only genuine playback states are forwarded: ``CONFIG_CHANGED`` and
        ``STATS_UPDATED`` are *signal* events published by services
        (ConfigService, stats) rather than the engine's playback state, so
        forwarding them would falsely flip the dock icon (and, before the
        PAUSED-only pin guard, falsely pin the dock) on every config change —
        e.g. a dock plugin toggle publishes ``CONFIG_CHANGED`` while playback
        is still ``PLAYING``.

        A ``CONFIG_CHANGED`` for the ``model`` section may carry a new
        ``model.media_types`` (from the web Settings page, the touchscreen
        panel or the dock itself); the shell config is re-sent then so the
        dock's media button shows the stored choice.
        """
        if event.state == State.CONFIG_CHANGED:
            self._refresh_media_types(event.payload)
            return
        if event.state not in _PLAYBACK_STATES:
            return
        state_name = event.state.name
        self._last_playback_state = state_name
        if self._running:
            self._send_command(PlaybackStateChangedCommand(state=state_name))

    def _refresh_media_types(self, payload: Any) -> None:
        """Re-send the shell config when ``model.media_types`` changed."""
        sections = payload.get("updated_sections", []) if isinstance(payload, dict) else []
        if "model" not in sections or not self._running:
            return
        if self._current_media_types() == self._last_media_types:
            return
        self._send_command(SetConfigCommand(config=self._worker_config()))

    # --- Event subscriptions ---

    def _subscribe_events(self) -> None:
        self._subscriber.subscribe(OverlayConfigChangedEvent, self._on_overlay_config_changed)
        self._subscriber.subscribe(RenderCommand, self._on_render_command)
        self._subscriber.subscribe(DisplayPowerEvent, self._on_display_power_event)
        self._subscriber.subscribe(RendererConfigUpdatedEvent, self._on_renderer_config_updated)
        self._subscriber.subscribe(CurrentMediaChangedEvent, self._on_media_changed)
        self._subscriber.subscribe(StateEvent, self._on_state_event)
        self._subscriber.subscribe(CommandEvent, self._on_command_event)
        self._subscribed = True

    def _unsubscribe_events(self) -> None:
        if self._subscribed:
            self._subscriber.unsubscribe(OverlayConfigChangedEvent, self._on_overlay_config_changed)
            self._subscriber.unsubscribe(RenderCommand, self._on_render_command)
            self._subscriber.unsubscribe(DisplayPowerEvent, self._on_display_power_event)
            self._subscriber.unsubscribe(
                RendererConfigUpdatedEvent, self._on_renderer_config_updated
            )
            self._subscriber.unsubscribe(CurrentMediaChangedEvent, self._on_media_changed)
            self._subscriber.unsubscribe(StateEvent, self._on_state_event)
            self._subscriber.unsubscribe(CommandEvent, self._on_command_event)
            self._subscribed = False

    def _on_overlay_config_changed(self, event: OverlayConfigChangedEvent) -> None:
        """Forward a live overlay config change to the worker."""
        self._overlay_config = dict(event.overlay_config)
        self._send_command(SetConfigCommand(config=self._worker_config()))

    def _on_media_changed(self, event: CurrentMediaChangedEvent) -> None:
        """Forward the current media to the worker so ``media_change`` plugins wake.

        The controller is in-process with the event bus, so this path bypasses
        the cross-origin ``/ws/state`` WebSocket (which the ``file://`` overlay
        shell may not be able to establish under WebKitGTK). The worker pushes
        the media to the shell via the same ``evaluate_javascript`` bridge used
        for config, so the text overlay's ``media_change`` trigger fires on
        every photo change (#757).
        """
        if not self._running:
            logger.warning(
                "Overlay media_changed received but overlay not running (dropped): file=%s",
                getattr(event.media_item.primary, "filepath", "?"),
            )
            return
        with self._on_screen_lock_ids:
            self._on_screen_media_ids = _display_item_media_ids(event.media_item)
        self._refresh_address()
        media = _display_item_to_overlay_dict(event.media_item)
        logger.debug(
            "Overlay media_changed: file=%s type=%s",
            media.get("file_path"),
            media.get("media_type"),
        )
        self._send_command(MediaChangedCommand(media=media))

    def _on_renderer_config_updated(self, event: RendererConfigUpdatedEvent) -> None:
        """Keep the injected ``time_fade`` live and re-push the shell config (#757).

        ``model.fade_time`` / ``RendererConfig.time_fade`` is the image blend
        duration the shell waits before revealing a ``media_change`` panel.
        Appearance edits publish this event; we update the stored value and
        re-push so the new blend time takes effect without an overlay restart.
        The event fires for every viewer/model change, so the push is skipped
        when the built config equals the last one: a push re-mounts the open
        panels, and the Settings panel would lose its unsaved times.
        """
        self._time_fade = float(event.config.time_fade)
        if not self._running:
            return
        previous = self._last_worker_config
        config = self._worker_config()
        if config == previous:
            # Most viewer/model edits (screen times, slide length, ...) do not
            # change what the shell shows. Re-pushing would re-mount every
            # open panel and lose the Settings panel's unsaved edits.
            return
        self._send_command(SetConfigCommand(config=config))

    def _on_render_command(self, event: RenderCommand) -> None:
        """Drive overlay opacity from video reveal render actions.

        On video promotion the overlay fades to opacity 0 (video shows through)
        but keeps capturing input; on park/wake it returns to opacity 1. The
        overlay is never withdrawn - it stays present and input-capturing.
        """
        action = event.render_action
        if action == RENDER_PROMOTE_VIDEO_REVEAL:
            self.set_opacity(0.0)
        elif action in (RENDER_PARK_VIDEO_REVEAL, RENDER_WAKE_VIDEO_REVEAL):
            self.set_opacity(1.0)

    def _on_display_power_event(self, event: DisplayPowerEvent) -> None:
        """Restart the worker when the display is turned back on.

        The overlay is a ``wlr-layer-shell`` surface bound to a specific Wayland
        output. When the display is powered off the compositor destroys that
        output and the layer-shell surface is orphaned (labwc: "view has no
        output"); when the display is powered back on the recreated output is a
        new object the orphaned surface never re-attaches to, so the overlay
        stays invisible until picframe is restarted. Respawning the worker
        re-runs the proven surface-creation path against the now-live output.

        The respawn runs off the single-threaded event bus worker (the socket
        wait can block up to ``_WORKER_SOCKET_TIMEOUT_SECONDS``) and is guarded
        so a burst of power events cannot stack restarts or race shutdown.
        """
        if not event.power_on or self._stopped:
            return
        if event.backlight_only:
            # Only the backlight was off; the output and this surface never went away.
            return
        self._schedule_respawn()

    def _schedule_respawn(self) -> None:
        """Guarded, single-flight worker respawn for display/output recovery.

        Driven by the ``DisplayPowerEvent`` (poll/watcher) path. The
        ``_restart_lock`` serializes the check-and-set of ``_restarting`` so a
        burst of events collapses to exactly one respawn; ``_stopped`` skips
        the respawn during an intentional shutdown.
        """
        if self._stopped:
            return
        with self._restart_lock:
            if self._restarting:
                return
            self._restarting = True
        thread = threading.Thread(target=self._restart_worker, daemon=True)
        thread.start()

    def _restart_worker(self) -> None:
        """Stop and re-``start`` the worker subprocess (display power-on path).

        Calls the internal cleanup directly rather than the public :meth:`stop`
        so the ``_stopped`` flag (shutdown-only) is never set during a respawn —
        otherwise a subsequent ``DisplayPowerEvent`` arriving while the restart
        thread is between cleanup and re-start would be incorrectly skipped.
        """
        try:
            logger.info("Display powered on; restarting overlay worker to re-attach layer surface.")
            self._unsubscribe_events()
            self._cleanup()
            self.start()
        except Exception as e:  # pragma: no cover - defensive; cleanup self-heals
            logger.error("Failed to restart overlay worker after display power-on: %s", e)
        finally:
            with self._restart_lock:
                self._restarting = False

    # --- Cleanup ---

    def _cleanup(self) -> None:
        self._running = False
        # Clear the cached on-screen set so a restarted worker (display power
        # cycle or recovery) uses the documented ``None`` fallback until it
        # reports fresh runtime visibility. Otherwise a ``REQUEST_STATE`` from
        # a freshly-connected browser replays the *previous* worker's stale
        # set, which can disagree with the new worker's initial boot state
        # (#771 review).
        with self._on_screen_lock:
            self._last_on_screen_plugins = None
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
        if self._worker_process:
            self._send_command(ShutdownCommand())
            try:
                self._worker_process.terminate()
                self._worker_process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self._worker_process.kill()
            except Exception:
                pass
        if os.path.exists(self._socket_path):
            try:
                os.remove(self._socket_path)
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self._cleanup()
        except Exception:
            pass


def _command_for_input_action(action: str) -> Command | None:
    """Map an overlay input action to a playback/system Command.

    Navigation actions (prev/next) map to playback commands; the
    danger-menu actions (#763, #740) map to system commands handled by
    :class:`SystemManager` (reboot/shutdown/restart) and
    :class:`DisplayPowerManager` (display off). The exception is ``stop``
    (:data:`INPUT_ACTION_STOP`) which maps to :data:`Command.STOP` — a
    graceful :class:`PlaybackEngine` shutdown that tears down the main
    loop in ``main.py`` rather than invoking a system manager.

    The dock/keyboard **toggle** action maps to :data:`Command.PAUSE` (#783),
    *not* :data:`Command.PLAY`: ``Command.PAUSE`` is the real toggle in the
    playback engine (``PAUSED`` -> resume, ``PLAYING``/``TRANSITIONING``/
    ``PREPARING_VIDEO`` -> pause), while ``Command.PLAY`` only resumes and
    can therefore never pause — so the dock and the ``p`` key were stuck in
    play-only and could not pause an image or video.
    """
    if action == INPUT_ACTION_PREV:
        return Command.PREV
    if action == INPUT_ACTION_NEXT:
        return Command.NEXT
    if action == INPUT_ACTION_TOGGLE:
        return Command.PAUSE
    if action == INPUT_ACTION_DISPLAY_OFF:
        return Command.DISPLAY_OFF
    if action == INPUT_ACTION_RESTART_SERVICE:
        return Command.RESTART_SERVICE
    if action == INPUT_ACTION_REBOOT_HOST:
        return Command.REBOOT_HOST
    if action == INPUT_ACTION_SHUTDOWN_HOST:
        return Command.SHUTDOWN_HOST
    if action == INPUT_ACTION_STOP:
        return Command.STOP
    if action == INPUT_ACTION_ROTATE_DISPLAY:
        return Command.ROTATE_DISPLAY
    return None


def _probe_webkit() -> bool:
    """Return ``True`` when a WebKitGTK typelib can be imported."""
    try:
        import gi
    except ImportError:
        return False
    for name, version in _WEBKIT_PROBE_VERSIONS:
        try:
            gi.require_version(name, version)
            return True
        except (ValueError, ImportError):
            continue
    return False
